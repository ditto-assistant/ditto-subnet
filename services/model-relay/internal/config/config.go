// Package config parses the model-relay's environment.
//
// The Go relay is a drop-in replacement for the Python platform's
// DITTO_ROLE=relay process, so it reads EXACTLY the environment variable
// names the Python relay reads (sourced from /opt/ditto-subnet/apps/platform/.env
// and .env.deploy on the host). A host cutover must need no env changes.
//
// Requiredness policy:
//   - Variables the relay actually consumes are validated as strictly as the
//     Python parser validates them (missing required values and unparsable
//     numerics fail boot loudly; there are no placeholder defaults for
//     required values).
//   - Platform-only variables (STORAGE_*, pricing, screener, dashboard,
//     efficiency-bonus knobs, ...) are tolerated and ignored: the relay never
//     reads them, and their presence or absence never affects boot.
package config

import (
	"fmt"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Role values accepted by the relay binary. The Python api_server accepts
// "platform" too; this binary IS the relay, so "platform" is a deploy error.
const RoleRelay = "relay"

var ss58Pattern = regexp.MustCompile(`^[1-9A-HJ-NP-Za-km-z]{47,48}$`)

// Embedding identity is pinned: the v7 contract froze the embedding space,
// and the Python check_config fails boot on any deviation. Mirrored here.
const (
	PinnedEmbeddingModel      = "perplexity/pplx-embed-v1-0.6b"
	PinnedEmbeddingProfile    = "dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1"
	PinnedEmbeddingProvider   = "Perplexity"
	PinnedEmbeddingDimensions = 768
)

// MaxInferenceTimeoutSeconds caps DITTO_INFERENCE_TIMEOUT_SECONDS below the
// scorer broker's fixed 100 s client timeout
// (services/dittobench-api/cmd/dittobench-api/inference_broker.go). The relay
// bounds a request's whole provider ladder by this one budget; the 5 s margin
// covers admission, settlement and the broker-to-relay hop, so a reply the
// relay charges for is still inside the window the broker waits for it.
const MaxInferenceTimeoutSeconds = 95

// Routing modes accepted by DITTO_INFERENCE_ROUTING_MODE.
const (
	RoutingModeAggregateThroughput = "aggregate_throughput"
	RoutingModeAdaptive            = "adaptive"
)

// Scored aggregate provider routing, selected live from the operator's
// scored_provider_routing board field (never from the environment).
//
//   - throughput: OpenRouter sorts the eligible ZDR providers by throughput.
//   - bf16_price_order_canary: benchmark_canary tickets use the bf16 price
//     order; every other ticket keeps throughput.
//   - bf16_price_order: every scored chat call uses the bf16 price order.
const (
	ScoredProviderRoutingThroughput     = "throughput"
	ScoredProviderRoutingBF16PriceOrder = "bf16_price_order"
	ScoredProviderRoutingBF16Canary     = "bf16_price_order_canary"
)

// Lookup resolves one environment variable, reporting presence. It matches
// os.LookupEnv so tests can substitute a map.
type Lookup func(key string) (string, bool)

// MapLookup adapts a map to a Lookup (test helper, but exported because the
// pg test harness uses it too).
func MapLookup(m map[string]string) Lookup {
	return func(key string) (string, bool) {
		v, ok := m[key]
		return v, ok
	}
}

// Config is everything the relay reads from the environment.
type Config struct {
	// Role is DITTO_ROLE. Empty or "relay" accepted; anything else fails boot.
	Role string

	// API server bind address: API_HOST / API_PORT — the same host/port env
	// the Python relay listens on.
	Host string
	Port int

	// LogLevel is API_LOG_LEVEL (a stdlib logging level name in Python;
	// mapped onto slog levels here). Invalid names fail boot.
	LogLevel string

	Postgres  PostgresConfig
	Chain     ChainConfig
	Inference InferenceProxyConfig
	Upload    UploadConfig
	Traces    TraceConfig
	// DittoRouter is the optional Ditto Router upstream for miners who linked
	// a Ditto account. Off by default; the centralized OpenRouter path is
	// untouched for everyone else and for every lane not listed.
	DittoRouter DittoRouterConfig
}

// DittoRouterConfig dogfoods Ditto's own Router as an inference upstream.
//
// A chat request is sent to the Router only when (1) Enabled, (2) the lane
// is listed in Lanes, and (3) the grant's agent belongs to a miner with an
// active miner_ditto_links row; the call then carries
// `X-Ditto-On-Behalf-Of: <ditto_user_id>` so Ditto's ledger names the
// consenting account. Anything else falls through to OpenRouter unchanged.
//
// The competition lane is the scored benchmark: enabling it requires the
// operator to acknowledge that the Router endpoint has memories OFF and a
// locked model, because a recall-enabled endpoint would leak context between
// miners and change what the benchmark measures. Screener-side inference
// (memories ON) is a different endpoint and a different lane.
type DittoRouterConfig struct {
	Enabled          bool     // DITTO_ROUTER_UPSTREAM_ENABLED, default false
	URL              string   // DITTO_ROUTER_UPSTREAM_URL, default https://inference.heyditto.ai/v1/chat/completions
	APIKey           string   // DITTO_ROUTER_API_KEY; REQUIRED when Enabled (unless seed-only with SeedAPIKey)
	SeedURL          string   // DITTO_ROUTER_SEED_UPSTREAM_URL; optional override for the "seed" lane (defaults to URL)
	SeedAPIKey       string   // DITTO_ROUTER_SEED_API_KEY; optional override for the "seed" lane (defaults to APIKey)
	OnBehalfOfHeader string   // DITTO_ROUTER_ON_BEHALF_OF_HEADER, default X-Ditto-On-Behalf-Of
	Lanes            []string // DITTO_ROUTER_LANES csv of {screener, competition, seed}; default empty (nothing routed)
	// RequireSpendConsent gates Ditto Router routing on a link row whose OAuth
	// grant includes credits:spend (user-billed endpoints). Default false keeps
	// sponsor-billed attribution working for identity-only links.
	RequireSpendConsent bool // DITTO_ROUTER_REQUIRE_SPEND_CONSENT, default false
	// CompetitionAck is DITTO_ROUTER_COMPETITION_ACK and must equal
	// CompetitionAckValue before "competition" may appear in Lanes.
	CompetitionAck string
}

// CompetitionAckValue is the exact acknowledgement an operator sets to route
// the scored benchmark lane through the Ditto Router.
const CompetitionAckValue = "memories-off-locked-model"

const (
	DittoRouterLaneScreener    = "screener"
	DittoRouterLaneCompetition = "competition"
	DittoRouterLaneSeed        = "seed"
)

// SeedConfig returns the DittoRouterConfig to use for the dedicated POST /seed
// lane, applying optional seed-specific URL and API key overrides.
func (c DittoRouterConfig) SeedConfig() DittoRouterConfig {
	out := c
	if out.SeedURL != "" {
		out.URL = out.SeedURL
	}
	if out.SeedAPIKey != "" {
		out.APIKey = out.SeedAPIKey
	}
	return out
}

// RoutesLane reports whether the Ditto Router upstream is on for lane.
func (c DittoRouterConfig) RoutesLane(lane string) bool {
	if !c.Enabled {
		return false
	}
	if lane == DittoRouterLaneSeed {
		if c.SeedAPIKey == "" && c.APIKey == "" {
			return false
		}
	} else if c.APIKey == "" {
		return false
	}
	for _, l := range c.Lanes {
		if l == lane {
			return true
		}
	}
	return false
}

// TraceConfig is the inference trace capture: every brokered call's bodies,
// usage and timing spooled to local disk and shipped to one or more
// S3-compatible buckets. Off by default; when on, the spool dir and at least
// one sink are required and validated at boot.
//
//	INFERENCE_TRACE_ENABLED=true
//	INFERENCE_TRACE_SPOOL_DIR=/opt/ditto-platform-relay/traces
//	INFERENCE_TRACE_SINKS=hippius,backblaze           # ordered, names are free-form labels
//	INFERENCE_TRACE_SINK_HIPPIUS_ENDPOINT=...         # defaults to HIPPIUS_ENDPOINT for the sink named "hippius"
//	INFERENCE_TRACE_SINK_HIPPIUS_REGION=...           # defaults to HIPPIUS_REGION
//	INFERENCE_TRACE_SINK_HIPPIUS_BUCKET=ditto-subnet-traces
//	INFERENCE_TRACE_SINK_HIPPIUS_ACCESS_KEY_ID=...    # defaults to HIPPIUS_ACCESS_KEY_ID
//	INFERENCE_TRACE_SINK_HIPPIUS_SECRET_ACCESS_KEY=.. # defaults to HIPPIUS_SECRET_ACCESS_KEY
//	INFERENCE_TRACE_SINK_HIPPIUS_REQUIRED=true        # default true: files stay on disk until this sink has them
//	INFERENCE_TRACE_SINK_HIPPIUS_PREFIX=              # optional key prefix inside the bucket
//	INFERENCE_TRACE_SINK_BACKBLAZE_ENDPOINT=https://s3.us-west-004.backblazeb2.com
//	INFERENCE_TRACE_SINK_BACKBLAZE_REGION=us-west-004
//	... (same keys per sink name, upper-cased, '-' and '.' become '_')
//	INFERENCE_TRACE_ROTATE_BYTES=67108864, INFERENCE_TRACE_ROTATE_SECONDS=300,
//	INFERENCE_TRACE_MAX_SPOOL_BYTES=8589934592, INFERENCE_TRACE_QUEUE_SIZE=4096,
//	INFERENCE_TRACE_EMBEDDING_VECTORS=true            # false strips data[].embedding from captured embedding bodies
type TraceConfig struct {
	Enabled          bool
	SpoolDir         string
	RotateBytes      int64
	RotateInterval   time.Duration
	MaxSpoolBytes    int64
	QueueSize        int
	EmbeddingVectors bool
	Sinks            []TraceSinkConfig
}

// TraceSinkConfig is one S3-compatible destination.
type TraceSinkConfig struct {
	Name            string
	Endpoint        string
	Region          string
	Bucket          string
	AccessKeyID     string
	SecretAccessKey string
	Required        bool
	PathStyle       bool
	Prefix          string
}

// UploadConfig is the narrow upload-admission surface served by the relay.
// Finalized-payment recovery is forwarded to the Python platform until the
// historical Substrate verifier is ported; ordinary checks stay in Go.
type UploadConfig struct {
	PaymentAddress      string
	MaxTarballSizeBytes int64
	LegacyBaseURL       string
}

// PostgresConfig mirrors ditto/db/config.py::parse_postgres_config_from_env.
type PostgresConfig struct {
	Host           string  // POSTGRES_HOST, default localhost
	Port           int     // POSTGRES_PORT, default 5432
	User           string  // POSTGRES_USER, REQUIRED
	Password       string  // POSTGRES_PASSWORD, REQUIRED
	Database       string  // POSTGRES_DB, REQUIRED
	PoolMinSize    int32   // POSTGRES_POOL_MIN_SIZE, default 2
	PoolMaxSize    int32   // POSTGRES_POOL_MAX_SIZE, default 10
	CommandTimeout float64 // POSTGRES_COMMAND_TIMEOUT seconds, default 30.0
}

// DSN renders the plain (non-SQLAlchemy) connection string with
// user/password/database percent-encoded, exactly like the Python
// parse_postgres_config_from_env (urllib.parse.quote(value, safe="")).
func (p PostgresConfig) DSN() string {
	esc := func(s string) string { return url.QueryEscape(s) }
	// url.QueryEscape encodes " " as "+"; Python's quote uses %20. Normalize.
	fix := func(s string) string { return strings.ReplaceAll(s, "+", "%20") }
	return fmt.Sprintf("postgresql://%s:%s@%s:%d/%s",
		fix(esc(p.User)), fix(esc(p.Password)), p.Host, p.Port, fix(esc(p.Database)))
}

// ChainConfig is the Pylon chain-client configuration; the relay needs it for
// the /health chain probe and the /exchange validator-permit check.
type ChainConfig struct {
	PylonURL string // PYLON_URL, default http://localhost:8001
	Netuid   int    // NETUID, default 118
	Network  string // SUBTENSOR_NETWORK, default finney

	// Auth: PYLON_OPEN_ACCESS_TOKEN, or the pair PYLON_IDENTITY_NAME +
	// PYLON_IDENTITY_TOKEN. One of the two forms is REQUIRED, matching the
	// Python boot behavior.
	OpenAccessToken string
	IdentityName    string
	IdentityToken   string

	// DITTO_DEV_ALLOW_UNPERMITTED_VALIDATOR (dev-only permit bypass; the
	// exchange path must refuse it on finney/mainnet).
	DevAllowUnpermittedValidator bool
}

// NetuidInt32 is NETUID as a Postgres int4. Load rejects any value outside
// [0, 2147483647], so the conversion never truncates.
func (c ChainConfig) NetuidInt32() int32 { return int32(c.Netuid) }

// InferenceProxyConfig mirrors the Python InferenceProxyConfig (section 10 of
// the DB contract / section 9 of the API contract). All limits validated with
// the same bounds; non-numeric numerics fail boot.
type InferenceProxyConfig struct {
	Enabled       bool   // DITTO_INFERENCE_PROXY_ENABLED, default false
	Required      bool   // DITTO_INFERENCE_PROXY_REQUIRED, default false
	PublicBaseURL string // DITTO_INFERENCE_PUBLIC_BASE_URL, default http://localhost:8000

	OpenRouterAPIKey   string // OPENROUTER_API_KEY; REQUIRED when Enabled
	PerplexityAPIKey   string // PERPLEXITY_API_KEY; optional
	DaniLabsAPIKey     string // DANILABS_API_KEY; optional, server-only
	DaniLabsTrialUntil string // DANILABS_FREE_TRIAL_UNTIL; RFC3339, required to route
	DaniLabsTrialScope string // DANILABS_TRIAL_SCOPE: canary or fleet
	DaniLabsPercent    int    // live board selection percentage; defaults to zero

	UpstreamURL          string // DITTO_INFERENCE_UPSTREAM_URL
	EmbeddingUpstreamURL string // DITTO_EMBEDDING_UPSTREAM_URL
	EmbeddingFallbackURL string // DITTO_EMBEDDING_FALLBACK_URL

	AllowedModels []string // DITTO_INFERENCE_ALLOWED_MODELS csv, 1..4 entries
	Provider      string   // DITTO_INFERENCE_PROVIDER, default nebius
	RoutingMode   string   // DITTO_INFERENCE_ROUTING_MODE
	// Optional provider cache affinity; independent generations remain separate.
	OpenRouterSessionAffinity bool // DITTO_INFERENCE_OPENROUTER_SESSION_AFFINITY, default false

	RequestBudget int   // DB-policy fallback default 16384, max 32768
	TokenBudget   int64 // DB-policy fallback default 25_000_000, max 200_000_000

	TicketConcurrency    int // DB-policy fallback default 16
	ValidatorConcurrency int // DB-policy fallback default 48
	GlobalConcurrency    int // DB-policy fallback default 96, cap 128
	TicketRPM            int // DITTO_INFERENCE_TICKET_RPM, default 1920
	ValidatorRPM         int // DITTO_INFERENCE_VALIDATOR_RPM, default 7680
	GlobalRPM            int // DITTO_INFERENCE_GLOBAL_RPM, default 23040, cap 100000

	RequestBodyBytes  int64 // DITTO_INFERENCE_REQUEST_BODY_BYTES, default 4 MiB, max 8 MiB
	ResponseBodyBytes int64 // DITTO_INFERENCE_RESPONSE_BODY_BYTES, default 2 MiB, max 8 MiB
	TimeoutSeconds    int   // DITTO_INFERENCE_TIMEOUT_SECONDS, default 90, range [1,MaxInferenceTimeoutSeconds]
	MaxOutputTokens   int   // DITTO_INFERENCE_MAX_OUTPUT_TOKENS, default 32768, max 65536

	// ConfirmationBackpressureRetry lets a confirmation lane re-dispatch a
	// provably receipt-free provider rejection once, instead of parking the
	// whole bundle for an operator retry.
	//
	// It is default-off and deliberately a gate rather than a fix: the
	// confirmation lane is single-shot by design, because re-dispatching a
	// frozen scored request changes what the shadow evidence attests. The
	// retry cannot duplicate provider work or billing -- that is enforced by
	// the receipt-free proof -- but whether a scored run may silently absorb a
	// provider 429 at all is an owner decision, not a relay default.
	ConfirmationBackpressureRetry bool

	// Coding inference is a separate, shadow-only capability. It never
	// inherits ordinary aggregate routing merely because the normal proxy is
	// enabled. Activation requires both this explicit gate and the reviewed
	// private-account guardrail attestation.
	CodingEnabled              bool
	CodingAccountGuardrail     string
	CodingValidatorConcurrency int
	CodingGlobalConcurrency    int

	EmbeddingModel      string // pinned, see PinnedEmbedding*
	EmbeddingProfile    string
	EmbeddingProvider   string
	EmbeddingDimensions int

	EmbeddingRequestBudget int   // DITTO_EMBEDDING_REQUEST_BUDGET, default+max 100000
	EmbeddingTokenBudget   int64 // DITTO_EMBEDDING_TOKEN_BUDGET, default+max 1e9

	EmbeddingTicketConcurrency    int // DB-policy fallback default 12
	EmbeddingValidatorConcurrency int // DB-policy fallback default 48
	EmbeddingGlobalConcurrency    int // DB-policy fallback default 96, cap 128
	EmbeddingTicketRPM            int // DITTO_EMBEDDING_TICKET_RPM, default 10000
	EmbeddingValidatorRPM         int // DITTO_EMBEDDING_VALIDATOR_RPM, default 40000
	EmbeddingGlobalRPM            int // DITTO_EMBEDDING_GLOBAL_RPM, default+cap 100000

	EmbeddingRequestBodyBytes  int64 // DITTO_EMBEDDING_REQUEST_BODY_BYTES, default+max 1 MiB
	EmbeddingResponseBodyBytes int64 // DITTO_EMBEDDING_RESPONSE_BODY_BYTES, default+max 16 MiB

	// Decision lane (TypeSafe Jev via OpenRouter System One). Authenticated
	// with OPENROUTER_API_KEY; no separate credential exists. The URL is a
	// credential boundary like the other OpenRouter pins. Whether the lane is
	// on, and its rails, come from the operator's decision_lane board
	// (applySettings); these are the off-by-default fallbacks.
	DecisionUpstreamURL          string // DITTO_DECISION_UPSTREAM_URL
	DecisionEnabled              bool   // DB-policy only, default false
	DecisionTicketConcurrency    int    // DB-policy fallback default 8
	DecisionValidatorConcurrency int    // DB-policy fallback default 32
	DecisionGlobalConcurrency    int    // DB-policy fallback default 64
	DecisionTicketRPM            int    // DB-policy fallback default 600
	DecisionValidatorRPM         int    // DB-policy fallback default 2400
	DecisionGlobalRPM            int    // DB-policy fallback default 6000

	// Dedicated POST /seed chat lane (SN-508). Live rails overlaid from the
	// operator's seed_lane board (applySettings); defaults match SeedLaneSettings.
	SeedEnabled              bool // DB-policy only, default true (SN-508 Part 2)
	SeedTicketConcurrency    int  // DB-policy fallback default 16
	SeedValidatorConcurrency int  // DB-policy fallback default 64
	SeedGlobalConcurrency    int  // DB-policy fallback default 256
	SeedTicketRPM            int  // DB-policy fallback default 960
	SeedValidatorRPM         int  // DB-policy fallback default 3840
	SeedGlobalRPM            int  // DB-policy fallback default 15360

	// ScoredProviderRouting is the board's scored_provider_routing value
	// (applySettings). The chat handler resolves the canary mode against the
	// ticket purpose before the provider call, so completeChatWithRecovery
	// only ever sees throughput or bf16_price_order. Empty means throughput.
	ScoredProviderRouting string
}

type envReader struct {
	lookup Lookup
	errs   []string
}

func (r *envReader) fail(format string, args ...any) {
	r.errs = append(r.errs, fmt.Sprintf(format, args...))
}

func (r *envReader) raw(key string) (string, bool) {
	v, ok := r.lookup(key)
	if !ok {
		return "", false
	}
	return v, true
}

// str returns a trimmed value or the default when unset/blank.
func (r *envReader) str(key, def string) string {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		return def
	}
	return strings.TrimSpace(v)
}

// required returns a trimmed value; unset or blank records a boot error.
func (r *envReader) required(key string) string {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		r.fail("missing required environment variable %s", key)
		return ""
	}
	return strings.TrimSpace(v)
}

func (r *envReader) intval(key string, def int) int {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		return def
	}
	n, err := strconv.Atoi(strings.TrimSpace(v))
	if err != nil {
		r.fail("%s must be an integer, got %q", key, v)
		return def
	}
	return n
}

func (r *envReader) int64val(key string, def int64) int64 {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		return def
	}
	n, err := strconv.ParseInt(strings.TrimSpace(v), 10, 64)
	if err != nil {
		r.fail("%s must be an integer, got %q", key, v)
		return def
	}
	return n
}

func (r *envReader) floatval(key string, def float64) float64 {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		return def
	}
	n, err := strconv.ParseFloat(strings.TrimSpace(v), 64)
	if err != nil {
		r.fail("%s must be a number, got %q", key, v)
		return def
	}
	return n
}

// truthy mirrors the Python parser: {1, true, yes, on} (case-insensitive).
func truthy(v string) bool {
	switch strings.ToLower(strings.TrimSpace(v)) {
	case "1", "true", "yes", "on":
		return true
	}
	return false
}

func (r *envReader) boolval(key string, def bool) bool {
	v, ok := r.raw(key)
	if !ok || strings.TrimSpace(v) == "" {
		return def
	}
	return truthy(v)
}

var logLevels = map[string]struct{}{
	"CRITICAL": {}, "FATAL": {}, "ERROR": {}, "WARN": {}, "WARNING": {},
	"INFO": {}, "DEBUG": {}, "NOTSET": {},
}

// LoadFromEnv parses the process environment.
func LoadFromEnv() (*Config, error) { return Load(os.LookupEnv) }

// Load parses configuration through the given lookup. It collects every
// problem it finds and fails with all of them at once, so a botched host env
// is diagnosed in one boot attempt.
func Load(lookup Lookup) (*Config, error) {
	r := &envReader{lookup: lookup}
	cfg := &Config{}

	// Role: this binary only serves the relay role.
	role := strings.ToLower(r.str("DITTO_ROLE", RoleRelay))
	if role != RoleRelay {
		r.fail("DITTO_ROLE must be %q (or unset) for the model-relay binary, got %q", RoleRelay, role)
	}
	cfg.Role = RoleRelay

	cfg.Host = r.str("API_HOST", "0.0.0.0")
	cfg.Port = r.intval("API_PORT", 8000)
	if cfg.Port < 1 || cfg.Port > 65535 {
		r.fail("API_PORT out of range: %d", cfg.Port)
	}
	cfg.LogLevel = strings.ToUpper(r.str("API_LOG_LEVEL", "INFO"))
	if _, ok := logLevels[cfg.LogLevel]; !ok {
		r.fail("API_LOG_LEVEL is not a recognized level name: %q", cfg.LogLevel)
	}

	cfg.Postgres = PostgresConfig{
		Host:           r.str("POSTGRES_HOST", "localhost"),
		Port:           r.intval("POSTGRES_PORT", 5432),
		User:           r.required("POSTGRES_USER"),
		Password:       r.required("POSTGRES_PASSWORD"),
		Database:       r.required("POSTGRES_DB"),
		PoolMinSize:    int32(r.intval("POSTGRES_POOL_MIN_SIZE", 2)),
		PoolMaxSize:    int32(r.intval("POSTGRES_POOL_MAX_SIZE", 10)),
		CommandTimeout: r.floatval("POSTGRES_COMMAND_TIMEOUT", 30.0),
	}
	if cfg.Postgres.PoolMinSize < 0 || cfg.Postgres.PoolMaxSize < 1 ||
		cfg.Postgres.PoolMinSize > cfg.Postgres.PoolMaxSize {
		r.fail("POSTGRES_POOL_MIN_SIZE/POSTGRES_POOL_MAX_SIZE invalid: min=%d max=%d",
			cfg.Postgres.PoolMinSize, cfg.Postgres.PoolMaxSize)
	}

	cfg.Chain = ChainConfig{
		PylonURL:                     r.str("PYLON_URL", "http://localhost:8001"),
		Netuid:                       r.intval("NETUID", 118),
		Network:                      r.str("SUBTENSOR_NETWORK", "finney"),
		OpenAccessToken:              r.str("PYLON_OPEN_ACCESS_TOKEN", ""),
		IdentityName:                 r.str("PYLON_IDENTITY_NAME", ""),
		IdentityToken:                r.str("PYLON_IDENTITY_TOKEN", ""),
		DevAllowUnpermittedValidator: r.boolval("DITTO_DEV_ALLOW_UNPERMITTED_VALIDATOR", false),
	}
	if cfg.Chain.Netuid < 0 || cfg.Chain.Netuid > 2147483647 {
		r.fail("NETUID must be between 0 and 2147483647, got %d", cfg.Chain.Netuid)
	}
	if (cfg.Chain.IdentityName == "") != (cfg.Chain.IdentityToken == "") {
		r.fail("PYLON_IDENTITY_NAME and PYLON_IDENTITY_TOKEN must be provided together")
	}
	hasIdentityPair := cfg.Chain.IdentityName != "" && cfg.Chain.IdentityToken != ""
	if cfg.Chain.OpenAccessToken == "" && !hasIdentityPair {
		r.fail("Pylon auth is required: set PYLON_OPEN_ACCESS_TOKEN or both PYLON_IDENTITY_NAME and PYLON_IDENTITY_TOKEN")
	}

	cfg.Upload = UploadConfig{
		PaymentAddress:      r.required("DITTO_UPLOAD_PAYMENT_ADDRESS"),
		MaxTarballSizeBytes: r.int64val("DITTO_MAX_TARBALL_SIZE_BYTES", 20*1024*1024),
		LegacyBaseURL:       strings.TrimRight(r.str("DITTO_UPLOAD_LEGACY_BASE_URL", "http://127.0.0.1:8000"), "/"),
	}
	if cfg.Upload.PaymentAddress != "" && !ss58Pattern.MatchString(cfg.Upload.PaymentAddress) {
		r.fail("DITTO_UPLOAD_PAYMENT_ADDRESS does not look like an SS58 address")
	}
	if cfg.Upload.MaxTarballSizeBytes < 1 {
		r.fail("DITTO_MAX_TARBALL_SIZE_BYTES must be positive, got %d", cfg.Upload.MaxTarballSizeBytes)
	}
	if u, err := url.Parse(cfg.Upload.LegacyBaseURL); err != nil || !u.IsAbs() || u.Host == "" || (u.Scheme != "http" && u.Scheme != "https") {
		r.fail("DITTO_UPLOAD_LEGACY_BASE_URL must be an absolute http/https URL, got %q", cfg.Upload.LegacyBaseURL)
	}

	cfg.Inference = loadInferenceProxy(r)
	cfg.Traces = loadTraces(r)
	cfg.DittoRouter = loadDittoRouter(r)

	if len(r.errs) > 0 {
		return nil, fmt.Errorf("config: %s", strings.Join(r.errs, "; "))
	}
	return cfg, nil
}

func loadDittoRouter(r *envReader) DittoRouterConfig {
	var lanes []string
	for _, lane := range strings.Split(r.str("DITTO_ROUTER_LANES", ""), ",") {
		if lane = strings.TrimSpace(lane); lane != "" {
			lanes = append(lanes, lane)
		}
	}
	cfg := DittoRouterConfig{
		Enabled:             r.boolval("DITTO_ROUTER_UPSTREAM_ENABLED", false),
		URL:                 r.str("DITTO_ROUTER_UPSTREAM_URL", "https://inference.heyditto.ai/v1/chat/completions"),
		APIKey:              r.str("DITTO_ROUTER_API_KEY", ""),
		SeedURL:             r.str("DITTO_ROUTER_SEED_UPSTREAM_URL", ""),
		SeedAPIKey:          r.str("DITTO_ROUTER_SEED_API_KEY", ""),
		OnBehalfOfHeader:    r.str("DITTO_ROUTER_ON_BEHALF_OF_HEADER", "X-Ditto-On-Behalf-Of"),
		Lanes:               lanes,
		RequireSpendConsent: r.boolval("DITTO_ROUTER_REQUIRE_SPEND_CONSENT", false),
		CompetitionAck:      r.str("DITTO_ROUTER_COMPETITION_ACK", ""),
	}
	if !cfg.Enabled {
		return cfg
	}
	seedOnly := len(cfg.Lanes) > 0
	for _, lane := range cfg.Lanes {
		if lane != DittoRouterLaneSeed {
			seedOnly = false
			break
		}
	}
	if cfg.APIKey == "" && !(seedOnly && cfg.SeedAPIKey != "") {
		r.fail("DITTO_ROUTER_API_KEY is required when DITTO_ROUTER_UPSTREAM_ENABLED is true")
	}
	// The same credential-boundary pin as the OpenRouter URLs: the relay
	// attaches the Router key to this URL, so only Ditto's inference hosts
	// (production, staging, or a pr-N/be-N preview) are acceptable.
	if u, err := url.Parse(cfg.URL); err != nil || u.Scheme != "https" || !dittoInferenceHost(u.Hostname()) ||
		u.Path != "/v1/chat/completions" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		r.fail("DITTO_ROUTER_UPSTREAM_URL must be Ditto's https .../v1/chat/completions, got %q", cfg.URL)
	}
	if cfg.SeedURL != "" {
		if u, err := url.Parse(cfg.SeedURL); err != nil || u.Scheme != "https" || !dittoInferenceHost(u.Hostname()) ||
			u.Path != "/v1/chat/completions" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
			r.fail("DITTO_ROUTER_SEED_UPSTREAM_URL must be Ditto's https .../v1/chat/completions, got %q", cfg.SeedURL)
		}
	}
	for _, lane := range cfg.Lanes {
		switch lane {
		case DittoRouterLaneScreener, DittoRouterLaneSeed:
		case DittoRouterLaneCompetition:
			if cfg.CompetitionAck != CompetitionAckValue {
				r.fail("DITTO_ROUTER_LANES includes competition; set DITTO_ROUTER_COMPETITION_ACK=%s to confirm the Router endpoint has memories off and a locked model", CompetitionAckValue)
			}
		default:
			r.fail("DITTO_ROUTER_LANES has unknown lane %q (screener, competition, seed)", lane)
		}
	}
	if strings.TrimSpace(cfg.OnBehalfOfHeader) == "" {
		r.fail("DITTO_ROUTER_ON_BEHALF_OF_HEADER must not be empty")
	}
	return cfg
}

func dittoInferenceHost(host string) bool {
	h := strings.ToLower(host)
	// router.heyditto.ai is the canonical production inference host once backend
	// #2675 lands; inference.heyditto.ai stays as its compatibility hostname.
	return h == "router.heyditto.ai" || h == "inference.heyditto.ai" || h == "api.heyditto.ai" || h == "staging-api.heyditto.ai" ||
		(strings.HasSuffix(h, "-api.heyditto.ai") && !strings.Contains(strings.TrimSuffix(h, "-api.heyditto.ai"), "."))
}

func loadInferenceProxy(r *envReader) InferenceProxyConfig {
	ip := InferenceProxyConfig{
		Enabled:       r.boolval("DITTO_INFERENCE_PROXY_ENABLED", false),
		Required:      r.boolval("DITTO_INFERENCE_PROXY_REQUIRED", false),
		PublicBaseURL: strings.TrimRight(r.str("DITTO_INFERENCE_PUBLIC_BASE_URL", "http://localhost:8000"), "/"),

		OpenRouterAPIKey:   r.str("OPENROUTER_API_KEY", ""),
		PerplexityAPIKey:   r.str("PERPLEXITY_API_KEY", ""),
		DaniLabsAPIKey:     r.str("DANILABS_API_KEY", ""),
		DaniLabsTrialUntil: r.str("DANILABS_FREE_TRIAL_UNTIL", ""),
		DaniLabsTrialScope: r.str("DANILABS_TRIAL_SCOPE", ""),

		UpstreamURL:          r.str("DITTO_INFERENCE_UPSTREAM_URL", "https://openrouter.ai/api/v1/chat/completions"),
		EmbeddingUpstreamURL: r.str("DITTO_EMBEDDING_UPSTREAM_URL", "https://openrouter.ai/api/v1/embeddings"),
		EmbeddingFallbackURL: r.str("DITTO_EMBEDDING_FALLBACK_URL", "https://api.perplexity.ai/v1/embeddings"),

		Provider:                  r.str("DITTO_INFERENCE_PROVIDER", "nebius"),
		RoutingMode:               r.str("DITTO_INFERENCE_ROUTING_MODE", RoutingModeAggregateThroughput),
		OpenRouterSessionAffinity: r.boolval("DITTO_INFERENCE_OPENROUTER_SESSION_AFFINITY", false),

		RequestBudget: 16384,
		TokenBudget:   25_000_000,

		TicketConcurrency:    16,
		ValidatorConcurrency: 48,
		GlobalConcurrency:    96,
		TicketRPM:            r.intval("DITTO_INFERENCE_TICKET_RPM", 1920),
		ValidatorRPM:         r.intval("DITTO_INFERENCE_VALIDATOR_RPM", 7680),
		GlobalRPM:            r.intval("DITTO_INFERENCE_GLOBAL_RPM", 23040),

		RequestBodyBytes:  r.int64val("DITTO_INFERENCE_REQUEST_BODY_BYTES", 4*1024*1024),
		ResponseBodyBytes: r.int64val("DITTO_INFERENCE_RESPONSE_BODY_BYTES", 2*1024*1024),
		TimeoutSeconds:    r.intval("DITTO_INFERENCE_TIMEOUT_SECONDS", 90),
		MaxOutputTokens:   r.intval("DITTO_INFERENCE_MAX_OUTPUT_TOKENS", 32768),

		ConfirmationBackpressureRetry: r.boolval("DITTO_CONFIRMATION_BACKPRESSURE_RETRY", false),

		CodingEnabled: r.boolval("DITTO_CODING_INFERENCE_ENABLED", false),
		CodingAccountGuardrail: r.str(
			"DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL",
			"",
		),
		CodingValidatorConcurrency: r.intval("DITTO_CODING_INFERENCE_VALIDATOR_CONCURRENCY", 4),
		CodingGlobalConcurrency:    r.intval("DITTO_CODING_INFERENCE_GLOBAL_CONCURRENCY", 16),

		EmbeddingModel:      r.str("DITTO_EMBEDDING_MODEL", PinnedEmbeddingModel),
		EmbeddingProfile:    r.str("DITTO_EMBEDDING_PROFILE", PinnedEmbeddingProfile),
		EmbeddingProvider:   r.str("DITTO_EMBEDDING_PROVIDER", PinnedEmbeddingProvider),
		EmbeddingDimensions: r.intval("DITTO_EMBEDDING_DIMENSIONS", PinnedEmbeddingDimensions),

		EmbeddingRequestBudget: r.intval("DITTO_EMBEDDING_REQUEST_BUDGET", 100_000),
		EmbeddingTokenBudget:   r.int64val("DITTO_EMBEDDING_TOKEN_BUDGET", 1_000_000_000),

		EmbeddingTicketConcurrency:    12,
		EmbeddingValidatorConcurrency: 48,
		EmbeddingGlobalConcurrency:    96,
		EmbeddingTicketRPM:            r.intval("DITTO_EMBEDDING_TICKET_RPM", 10_000),
		EmbeddingValidatorRPM:         r.intval("DITTO_EMBEDDING_VALIDATOR_RPM", 40_000),
		EmbeddingGlobalRPM:            r.intval("DITTO_EMBEDDING_GLOBAL_RPM", 100_000),

		EmbeddingRequestBodyBytes:  r.int64val("DITTO_EMBEDDING_REQUEST_BODY_BYTES", 1*1024*1024),
		EmbeddingResponseBodyBytes: r.int64val("DITTO_EMBEDDING_RESPONSE_BODY_BYTES", 16*1024*1024),

		DecisionUpstreamURL:          r.str("DITTO_DECISION_UPSTREAM_URL", "https://openrouter.ai/api/v1/systemone"),
		DecisionTicketConcurrency:    8,
		DecisionValidatorConcurrency: 32,
		DecisionGlobalConcurrency:    64,
		DecisionTicketRPM:            600,
		DecisionValidatorRPM:         2400,
		DecisionGlobalRPM:            6000,

		SeedEnabled:              true,
		SeedTicketConcurrency:    16,
		SeedValidatorConcurrency: 64,
		SeedGlobalConcurrency:    256,
		SeedTicketRPM:            960,
		SeedValidatorRPM:         3840,
		SeedGlobalRPM:            15360,
	}

	models := strings.Split(r.str("DITTO_INFERENCE_ALLOWED_MODELS", "qwen/qwen3-32b,openai/gpt-oss-20b,z-ai/glm-5.3-flash"), ",")
	for _, m := range models {
		if m = strings.TrimSpace(m); m != "" {
			ip.AllowedModels = append(ip.AllowedModels, m)
		}
	}

	validateInferenceProxy(r, &ip)
	return ip
}

func validateInferenceProxy(r *envReader, ip *InferenceProxyConfig) {
	if ip.Enabled && ip.OpenRouterAPIKey == "" {
		r.fail("OPENROUTER_API_KEY is required when DITTO_INFERENCE_PROXY_ENABLED is true")
	}
	if ip.Required && !ip.Enabled {
		r.fail("DITTO_INFERENCE_PROXY_REQUIRED requires DITTO_INFERENCE_PROXY_ENABLED")
	}
	if ip.CodingEnabled {
		if ip.OpenRouterAPIKey == "" {
			r.fail("OPENROUTER_API_KEY is required when DITTO_CODING_INFERENCE_ENABLED is true")
		}
		if ip.CodingAccountGuardrail != "openrouter_private_account_v1" {
			r.fail("DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL must attest openrouter_private_account_v1 when coding inference is enabled")
		}
	} else if ip.CodingAccountGuardrail != "" {
		r.fail("DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL requires DITTO_CODING_INFERENCE_ENABLED")
	}
	if ip.CodingValidatorConcurrency < 1 || ip.CodingValidatorConcurrency > 32 {
		r.fail("DITTO_CODING_INFERENCE_VALIDATOR_CONCURRENCY out of range: %d (must be 1..32)", ip.CodingValidatorConcurrency)
	}
	if ip.CodingGlobalConcurrency < ip.CodingValidatorConcurrency || ip.CodingGlobalConcurrency > 64 {
		r.fail("DITTO_CODING_INFERENCE_GLOBAL_CONCURRENCY out of range: %d (must be validator concurrency..64)", ip.CodingGlobalConcurrency)
	}
	if u, err := url.Parse(ip.PublicBaseURL); err != nil || !u.IsAbs() || u.Host == "" || (u.Scheme != "http" && u.Scheme != "https") {
		r.fail("DITTO_INFERENCE_PUBLIC_BASE_URL must be an absolute http/https URL, got %q", ip.PublicBaseURL)
	}
	validateProviderURL := func(name, raw, host, path, description string) {
		u, err := url.Parse(raw)
		if err != nil || u.Scheme != "https" || !strings.EqualFold(u.Hostname(), host) ||
			u.Path != path || u.EscapedPath() != path || u.User != nil || u.RawQuery != "" ||
			u.Fragment != "" || (u.Port() != "" && u.Port() != "443") {
			r.fail("%s must be %s, got %q", name, description, raw)
		}
	}
	// These pins are credential boundaries, not just convenient defaults. The
	// relay attaches provider bearer tokens to these URLs, so a typo or hostile
	// environment override must fail boot instead of forwarding a secret to an
	// arbitrary host. Keep this identical to apps/platform check_config().
	validateProviderURL("DITTO_INFERENCE_UPSTREAM_URL", ip.UpstreamURL,
		"openrouter.ai", "/api/v1/chat/completions", "OpenRouter chat completions")
	validateProviderURL("DITTO_EMBEDDING_UPSTREAM_URL", ip.EmbeddingUpstreamURL,
		"openrouter.ai", "/api/v1/embeddings", "OpenRouter embeddings")
	validateProviderURL("DITTO_EMBEDDING_FALLBACK_URL", ip.EmbeddingFallbackURL,
		"api.perplexity.ai", "/v1/embeddings", "Perplexity embeddings")
	validateProviderURL("DITTO_DECISION_UPSTREAM_URL", ip.DecisionUpstreamURL,
		"openrouter.ai", "/api/v1/systemone", "OpenRouter System One")
	if ip.RoutingMode != RoutingModeAggregateThroughput && ip.RoutingMode != RoutingModeAdaptive {
		r.fail("DITTO_INFERENCE_ROUTING_MODE must be %q or %q, got %q",
			RoutingModeAggregateThroughput, RoutingModeAdaptive, ip.RoutingMode)
	}
	if n := len(ip.AllowedModels); n < 1 || n > 4 {
		r.fail("DITTO_INFERENCE_ALLOWED_MODELS must list 1-4 models, got %d", n)
	}

	pos := func(name string, v int64, maxv int64) {
		if v < 1 || v > maxv {
			r.fail("%s out of range: %d (must be 1..%d)", name, v, maxv)
		}
	}
	pos("chat_request_budget", int64(ip.RequestBudget), 32768)
	pos("chat_token_budget", ip.TokenBudget, 200_000_000)
	pos("DITTO_INFERENCE_REQUEST_BODY_BYTES", ip.RequestBodyBytes, 8*1024*1024)
	pos("DITTO_INFERENCE_RESPONSE_BODY_BYTES", ip.ResponseBodyBytes, 8*1024*1024)
	pos("DITTO_INFERENCE_MAX_OUTPUT_TOKENS", int64(ip.MaxOutputTokens), 65536)
	if ip.TimeoutSeconds < 1 || ip.TimeoutSeconds > MaxInferenceTimeoutSeconds {
		r.fail("DITTO_INFERENCE_TIMEOUT_SECONDS out of range: %d (must be 1..%d)",
			ip.TimeoutSeconds, MaxInferenceTimeoutSeconds)
	}

	hierarchy := func(names [3]string, a, b, c, cap int) {
		if a < 1 || b < 1 || c < 1 || a > b || b > c || c > cap {
			r.fail("%s <= %s <= %s <= %d violated: %d/%d/%d", names[0], names[1], names[2], cap, a, b, c)
		}
	}
	hierarchy([3]string{"chat_per_ticket_concurrency", "chat_per_validator_concurrency", "chat_global_concurrency"},
		ip.TicketConcurrency, ip.ValidatorConcurrency, ip.GlobalConcurrency, 128)
	hierarchy([3]string{"DITTO_INFERENCE_TICKET_RPM", "DITTO_INFERENCE_VALIDATOR_RPM", "DITTO_INFERENCE_GLOBAL_RPM"},
		ip.TicketRPM, ip.ValidatorRPM, ip.GlobalRPM, 100_000)
	hierarchy([3]string{"embedding_per_ticket_concurrency", "embedding_per_validator_concurrency", "embedding_global_concurrency"},
		ip.EmbeddingTicketConcurrency, ip.EmbeddingValidatorConcurrency, ip.EmbeddingGlobalConcurrency, 128)
	hierarchy([3]string{"DITTO_EMBEDDING_TICKET_RPM", "DITTO_EMBEDDING_VALIDATOR_RPM", "DITTO_EMBEDDING_GLOBAL_RPM"},
		ip.EmbeddingTicketRPM, ip.EmbeddingValidatorRPM, ip.EmbeddingGlobalRPM, 100_000)

	pos("DITTO_EMBEDDING_REQUEST_BUDGET", int64(ip.EmbeddingRequestBudget), 100_000)
	pos("DITTO_EMBEDDING_TOKEN_BUDGET", ip.EmbeddingTokenBudget, 1_000_000_000)
	pos("DITTO_EMBEDDING_REQUEST_BODY_BYTES", ip.EmbeddingRequestBodyBytes, 1*1024*1024)
	pos("DITTO_EMBEDDING_RESPONSE_BODY_BYTES", ip.EmbeddingResponseBodyBytes, 16*1024*1024)

	// Embedding identity is frozen by the v7 contract; any deviation fails
	// boot exactly like the Python check_config.
	if ip.EmbeddingModel != PinnedEmbeddingModel {
		r.fail("DITTO_EMBEDDING_MODEL is pinned to %q, got %q", PinnedEmbeddingModel, ip.EmbeddingModel)
	}
	if ip.EmbeddingProfile != PinnedEmbeddingProfile {
		r.fail("DITTO_EMBEDDING_PROFILE is pinned to %q, got %q", PinnedEmbeddingProfile, ip.EmbeddingProfile)
	}
	if ip.EmbeddingProvider != PinnedEmbeddingProvider {
		r.fail("DITTO_EMBEDDING_PROVIDER is pinned to %q, got %q", PinnedEmbeddingProvider, ip.EmbeddingProvider)
	}
	if ip.EmbeddingDimensions != PinnedEmbeddingDimensions {
		r.fail("DITTO_EMBEDDING_DIMENSIONS is pinned to %d, got %d", PinnedEmbeddingDimensions, ip.EmbeddingDimensions)
	}
}

// loadTraces parses INFERENCE_TRACE_*. A disabled capture ignores every
// other key; an enabled one fails boot on anything it cannot ship with.
func loadTraces(r *envReader) TraceConfig {
	tc := TraceConfig{
		Enabled:          r.boolval("INFERENCE_TRACE_ENABLED", false),
		SpoolDir:         r.str("INFERENCE_TRACE_SPOOL_DIR", ""),
		RotateBytes:      r.int64val("INFERENCE_TRACE_ROTATE_BYTES", 64<<20),
		RotateInterval:   time.Duration(r.intval("INFERENCE_TRACE_ROTATE_SECONDS", 300)) * time.Second,
		MaxSpoolBytes:    r.int64val("INFERENCE_TRACE_MAX_SPOOL_BYTES", 8<<30),
		QueueSize:        r.intval("INFERENCE_TRACE_QUEUE_SIZE", 4096),
		EmbeddingVectors: r.boolval("INFERENCE_TRACE_EMBEDDING_VECTORS", true),
	}
	if !tc.Enabled {
		return tc
	}
	if tc.SpoolDir == "" {
		r.fail("INFERENCE_TRACE_SPOOL_DIR is required when INFERENCE_TRACE_ENABLED is set")
	}
	if tc.RotateBytes < 1<<20 || tc.RotateBytes > 1<<31 {
		r.fail("INFERENCE_TRACE_ROTATE_BYTES must be between 1 MiB and 2 GiB, got %d", tc.RotateBytes)
	}
	if tc.RotateInterval < 10*time.Second || tc.RotateInterval > 24*time.Hour {
		r.fail("INFERENCE_TRACE_ROTATE_SECONDS must be between 10 and 86400")
	}
	if tc.MaxSpoolBytes < 64<<20 {
		r.fail("INFERENCE_TRACE_MAX_SPOOL_BYTES must be at least 64 MiB, got %d", tc.MaxSpoolBytes)
	}
	if tc.QueueSize < 16 || tc.QueueSize > 1<<20 {
		r.fail("INFERENCE_TRACE_QUEUE_SIZE must be between 16 and 1048576, got %d", tc.QueueSize)
	}
	names := strings.Split(r.str("INFERENCE_TRACE_SINKS", ""), ",")
	seen := map[string]bool{}
	for _, raw := range names {
		name := strings.ToLower(strings.TrimSpace(raw))
		if name == "" {
			continue
		}
		if seen[name] {
			r.fail("INFERENCE_TRACE_SINKS lists %q twice", name)
			continue
		}
		seen[name] = true
		tc.Sinks = append(tc.Sinks, loadTraceSink(r, name))
	}
	if len(tc.Sinks) == 0 {
		r.fail("INFERENCE_TRACE_SINKS must name at least one sink when INFERENCE_TRACE_ENABLED is set")
	}
	return tc
}

// loadTraceSink reads INFERENCE_TRACE_SINK_<NAME>_*; the sink named
// "hippius" inherits the Platform's HIPPIUS_* credentials so the live relay
// needs only a bucket name to start shipping.
func loadTraceSink(r *envReader, name string) TraceSinkConfig {
	upper := strings.ToUpper(strings.NewReplacer("-", "_", ".", "_").Replace(name))
	key := func(suffix string) string { return "INFERENCE_TRACE_SINK_" + upper + "_" + suffix }
	inherit := func(suffix, fallbackKey, def string) string {
		if v := r.str(key(suffix), ""); v != "" {
			return v
		}
		if name == "hippius" {
			return r.str(fallbackKey, def)
		}
		return def
	}
	sc := TraceSinkConfig{
		Name:            name,
		Endpoint:        inherit("ENDPOINT", "HIPPIUS_ENDPOINT", ""),
		Region:          inherit("REGION", "HIPPIUS_REGION", ""),
		Bucket:          r.str(key("BUCKET"), ""),
		AccessKeyID:     inherit("ACCESS_KEY_ID", "HIPPIUS_ACCESS_KEY_ID", ""),
		SecretAccessKey: inherit("SECRET_ACCESS_KEY", "HIPPIUS_SECRET_ACCESS_KEY", ""),
		Required:        r.boolval(key("REQUIRED"), true),
		PathStyle:       r.boolval(key("PATH_STYLE"), true),
		Prefix:          strings.Trim(r.str(key("PREFIX"), ""), "/"),
	}
	if name == "hippius" && sc.Bucket == "" {
		sc.Bucket = "ditto-subnet-traces"
	}
	if name == "hippius" && sc.Region == "" {
		sc.Region = "decentralized"
	}
	if sc.Endpoint == "" {
		r.fail("%s is required", key("ENDPOINT"))
	} else if u, err := url.Parse(sc.Endpoint); err != nil || !u.IsAbs() || u.Host == "" || (u.Scheme != "http" && u.Scheme != "https") {
		r.fail("%s must be an absolute http/https URL, got %q", key("ENDPOINT"), sc.Endpoint)
	}
	if sc.Bucket == "" {
		r.fail("%s is required", key("BUCKET"))
	}
	if sc.AccessKeyID == "" || sc.SecretAccessKey == "" {
		r.fail("%s and %s are required", key("ACCESS_KEY_ID"), key("SECRET_ACCESS_KEY"))
	}
	if name == "hippius" && sc.AccessKeyID != "" && !strings.HasPrefix(sc.AccessKeyID, "hip_") {
		r.fail("%s must be a Hippius access key (hip_...)", key("ACCESS_KEY_ID"))
	}
	return sc
}
