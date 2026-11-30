package main

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	// maxSeedBodyBytes caps one POST /seed body (a whole generator round
	// dataset is capped at 32 MiB; an oracle wave is at most 32 pairs).
	maxSeedBodyBytes = 32 << 20
	// maxRunBodyBytes comfortably accepts and skips full v18 tool catalogs.
	maxRunBodyBytes = 64 << 20

	defaultShutdownTimeout = 30 * time.Second
)

func authorizeRequest(r *http.Request, expectedToken string) bool {
	if expectedToken == "" {
		return true
	}
	authHeader := r.Header.Get("Authorization")
	const prefix = "Bearer "
	if !strings.HasPrefix(authHeader, prefix) {
		return false
	}
	token := authHeader[len(prefix):]
	return subtle.ConstantTimeCompare([]byte(token), []byte(expectedToken)) == 1
}

func newHandler(oracle *Oracle) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{
			"status": "ok",
			"capabilities": []string{
				CapabilityCaseScopedInference,
				CapabilityMemoryOnlyOracle,
			},
		})
	})

	mux.HandleFunc("POST /seed", func(w http.ResponseWriter, r *http.Request) {
		if !authorizeRequest(r, oracle.cfg.AuthToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "unauthorized"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, maxSeedBodyBytes)
		var req SeedRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			var maxBytesErr *http.MaxBytesError
			if errors.As(err, &maxBytesErr) {
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "seed request too large"})
				return
			}
			log.Printf("/seed decode failed: %v", err)
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid /seed request"})
			return
		}
		resp, err := oracle.Seed(req)
		if err != nil {
			if errors.Is(err, ErrSeedLimitExceeded) {
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "seed memory limit exceeded"})
				return
			}
			log.Printf("/seed failed: %v", err)
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "seed failed"})
			return
		}
		writeJSON(w, http.StatusOK, resp)
	})

	mux.HandleFunc("POST /run", func(w http.ResponseWriter, r *http.Request) {
		if !authorizeRequest(r, oracle.cfg.AuthToken) {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "unauthorized"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, maxRunBodyBytes)
		var req RunRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			var maxBytesErr *http.MaxBytesError
			if errors.As(err, &maxBytesErr) {
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "run request too large"})
				return
			}
			log.Printf("/run decode failed: %v", err)
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid /run request"})
			return
		}
		if !SupportsBenchVersion(req.BenchVersion) {
			writeJSON(w, http.StatusBadRequest, map[string]string{
				"error": fmt.Sprintf("unsupported bench_version %d", req.BenchVersion),
			})
			return
		}
		if err := oracle.ValidateInferenceURL(req.InferenceBaseURL); err != nil {
			if errors.Is(err, ErrUntrustedInferenceURL) {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "untrusted inference_base_url"})
				return
			}
			log.Printf("/run configuration error (case_id=%q): %v", req.CaseID, err)
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "oracle run failed"})
			return
		}
		if err := oracle.CheckRunAdmission(); err != nil {
			writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "run admission limit exceeded"})
			return
		}
		resp, err := oracle.Run(r.Context(), req)
		if err != nil {
			switch {
			case errors.Is(err, ErrUntrustedInferenceURL):
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "untrusted inference_base_url"})
			case errors.Is(err, ErrRunLimitExceeded):
				writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "run admission limit exceeded"})
			default:
				log.Printf("/run failed (case_id=%q): %v", req.CaseID, err)
				writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "oracle run failed"})
			}
			return
		}
		writeJSON(w, http.StatusOK, resp)
	})

	return mux
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func defaultPort() int {
	if raw := strings.TrimSpace(os.Getenv("PORT")); raw != "" {
		if p, err := strconv.Atoi(raw); err == nil && p > 0 && p <= 65535 {
			return p
		}
	}
	return 8080
}

func isSandboxProvider(provider string) bool {
	switch strings.ToLower(strings.TrimSpace(provider)) {
	case "platform", "chutes":
		return true
	default:
		return false
	}
}

func isLoopbackHost(host string) bool {
	trimmed := strings.TrimSpace(host)
	if strings.EqualFold(trimmed, "localhost") {
		return true
	}
	ip := net.ParseIP(trimmed)
	return ip != nil && ip.IsLoopback()
}

func defaultHost(provider string) string {
	if raw := strings.TrimSpace(os.Getenv("DITTOBENCH_BIND_HOST")); raw != "" {
		return raw
	}
	// Inside the validator/screener container sandbox (isolated bridge,
	// DITTOBENCH_PROVIDER=platform|chutes), the container must listen on
	// 0.0.0.0 so the validator host's port forward can reach it. Outside the
	// sandbox, default to loopback so a local provider API key is never
	// exposed on all interfaces by accident.
	if isSandboxProvider(provider) {
		return "0.0.0.0"
	}
	return "127.0.0.1"
}

func validateBindPosture(host, provider, authToken string) error {
	if isLoopbackHost(host) || isSandboxProvider(provider) || strings.TrimSpace(authToken) != "" {
		return nil
	}
	return fmt.Errorf(
		"refusing to bind non-loopback host %q without DITTOBENCH_ORACLE_AUTH_TOKEN outside validator sandbox (DITTOBENCH_PROVIDER=platform)",
		host,
	)
}

func validateRuntimeConfig(host, provider string, cfg OracleConfig) error {
	if err := validateBindPosture(host, provider, cfg.AuthToken); err != nil {
		return err
	}
	if _, err := parseStrictHTTPURL(cfg.BaseURL); err != nil {
		return fmt.Errorf("invalid configured inference base URL (set DITTOBENCH_INFERENCE_BASE_URL): %w", err)
	}
	return nil
}

// runServer serves until ctx is cancelled, then waits for srv.Shutdown to drain
// active requests (up to shutdownTimeout) before returning. If Serve returns
// unexpectedly while ctx is still active, the shutdown goroutine is cancelled
// and joined so no goroutine is leaked.
func runServer(ctx context.Context, srv *http.Server, ln net.Listener, shutdownTimeout time.Duration) error {
	shutdownTrigger, cancelShutdown := context.WithCancel(ctx)
	defer cancelShutdown()

	shutdownErrCh := make(chan error, 1)
	go func() {
		<-shutdownTrigger.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		shutdownErrCh <- srv.Shutdown(shutdownCtx)
	}()

	err := srv.Serve(ln)
	cancelShutdown()
	if err != nil && !errors.Is(err, http.ErrServerClosed) {
		<-shutdownErrCh
		return err
	}
	return <-shutdownErrCh
}

func main() {
	provider := os.Getenv("DITTOBENCH_PROVIDER")
	host := flag.String("host", defaultHost(provider), "HTTP listen host")
	port := flag.Int("port", defaultPort(), "HTTP listen port")
	flag.Parse()

	cfg := OracleConfigFromEnv()
	if err := validateRuntimeConfig(*host, provider, cfg); err != nil {
		log.Fatal(err)
	}
	oracle := NewOracle(cfg)

	addr := net.JoinHostPort(*host, strconv.Itoa(*port))
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		log.Fatalf("listen %s: %v", addr, err)
	}

	srv := &http.Server{
		Addr:              addr,
		Handler:           newHandler(oracle),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       5 * time.Minute,
		WriteTimeout:      5 * time.Minute,
		IdleTimeout:       90 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	log.Printf(
		"dittobench-frontier-oracle listening on %s (model=%s, max_context_chars=%d, auth=%t, tools=disabled)",
		ln.Addr(), cfg.Model, cfg.MaxContextChars, cfg.AuthToken != "",
	)
	if err := runServer(ctx, srv, ln, defaultShutdownTimeout); err != nil {
		log.Fatalf("server error: %v", err)
	}
}
