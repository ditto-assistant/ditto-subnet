package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	maxSeedBodyBytes = 256 << 20 // matches starter-kit /seed limit
	maxRunBodyBytes  = 64 << 20  // comfortably accepts and skips full v18 tool catalogs
)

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
		r.Body = http.MaxBytesReader(w, r.Body, maxSeedBodyBytes)
		var req SeedRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid /seed request: " + err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, oracle.Seed(req))
	})

	mux.HandleFunc("POST /run", func(w http.ResponseWriter, r *http.Request) {
		r.Body = http.MaxBytesReader(w, r.Body, maxRunBodyBytes)
		var req RunRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid /run request: " + err.Error()})
			return
		}
		if !SupportsBenchVersion(req.BenchVersion) {
			writeJSON(w, http.StatusBadRequest, map[string]string{
				"error": fmt.Sprintf("unsupported bench_version %d", req.BenchVersion),
			})
			return
		}
		resp, err := oracle.Run(r.Context(), req)
		if err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": err.Error()})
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

func main() {
	port := flag.Int("port", defaultPort(), "HTTP listen port")
	flag.Parse()

	cfg := OracleConfigFromEnv()
	oracle := NewOracle(cfg)

	srv := &http.Server{
		Addr:              fmt.Sprintf("0.0.0.0:%d", *port),
		Handler:           newHandler(oracle),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       5 * time.Minute,
		WriteTimeout:      5 * time.Minute,
		IdleTimeout:       90 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutdownCtx)
	}()

	log.Printf(
		"dittobench-frontier-oracle listening on %s (model=%s, max_context_chars=%d, tools=disabled)",
		srv.Addr, cfg.Model, cfg.MaxContextChars,
	)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("server error: %v", err)
	}
}
