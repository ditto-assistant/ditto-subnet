package config

import (
	"strconv"
	"strings"
	"testing"
)

// minimalEnv is the smallest environment that boots: the required Postgres
// triple, Pylon auth, and upload payment destination.
func minimalEnv() map[string]string {
	return map[string]string{
		"POSTGRES_USER":                "ditto",
		"POSTGRES_PASSWORD":            "secret",
		"POSTGRES_DB":                  "ditto_platform",
		"PYLON_OPEN_ACCESS_TOKEN":      "token",
		"DITTO_UPLOAD_PAYMENT_ADDRESS": "5NotARea1SS58AddressTestFixtureDoNotSendTaoHere",
	}
}

func TestCodingInferenceRequiresIndependentGateKeyAndGuardrail(t *testing.T) {
	enabled := minimalEnv()
	enabled["DITTO_CODING_INFERENCE_ENABLED"] = "1"
	if _, err := Load(MapLookup(enabled)); err == nil || !strings.Contains(err.Error(), "OPENROUTER_API_KEY") {
		t.Fatalf("coding without provider key err=%v", err)
	}
	enabled["OPENROUTER_API_KEY"] = "private-test-key"
	if _, err := Load(MapLookup(enabled)); err == nil || !strings.Contains(err.Error(), "ACCOUNT_GUARDRAIL") {
		t.Fatalf("coding without guardrail err=%v", err)
	}
	enabled["DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL"] = "wrong-profile"
	if _, err := Load(MapLookup(enabled)); err == nil {
		t.Fatal("coding with wrong account guardrail must fail")
	}
	enabled["DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL"] = "openrouter_private_account_v1"
	cfg, err := Load(MapLookup(enabled))
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Inference.CodingEnabled || cfg.Inference.Enabled {
		t.Fatalf("coding gate must not enable ordinary inference: %+v", cfg.Inference)
	}

	disabled := minimalEnv()
	disabled["DITTO_CODING_INFERENCE_ACCOUNT_GUARDRAIL"] = "openrouter_private_account_v1"
	if _, err := Load(MapLookup(disabled)); err == nil {
		t.Fatal("guardrail attestation without the coding gate must fail")
	}
	for name, values := range map[string]map[string]string{
		"validator zero": {"DITTO_CODING_INFERENCE_VALIDATOR_CONCURRENCY": "0"},
		"validator high": {"DITTO_CODING_INFERENCE_VALIDATOR_CONCURRENCY": "33"},
		"global below validator": {
			"DITTO_CODING_INFERENCE_VALIDATOR_CONCURRENCY": "8",
			"DITTO_CODING_INFERENCE_GLOBAL_CONCURRENCY":    "7",
		},
		"global high": {"DITTO_CODING_INFERENCE_GLOBAL_CONCURRENCY": "65"},
	} {
		t.Run(name, func(t *testing.T) {
			env := minimalEnv()
			for key, value := range values {
				env[key] = value
			}
			if _, err := Load(MapLookup(env)); err == nil {
				t.Fatal("invalid coding concurrency was accepted")
			}
		})
	}
}

func TestUploadConfigValidation(t *testing.T) {
	env := minimalEnv()
	delete(env, "DITTO_UPLOAD_PAYMENT_ADDRESS")
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("missing upload payment address must fail boot")
	}
	env = minimalEnv()
	env["DITTO_MAX_TARBALL_SIZE_BYTES"] = "0"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("non-positive upload cap must fail boot")
	}
	env = minimalEnv()
	env["DITTO_UPLOAD_LEGACY_BASE_URL"] = "localhost:8000"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("relative legacy URL must fail boot")
	}
	env = minimalEnv()
	env["DITTO_UPLOAD_PAYMENT_ADDRESS"] = "not-an-address"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("invalid payment address must fail boot")
	}
}

func TestNetuidValidation(t *testing.T) {
	for _, value := range []string{"-1", "2147483648", "invalid"} {
		t.Run("invalid_"+value, func(t *testing.T) {
			env := minimalEnv()
			env["NETUID"] = value
			if _, err := Load(MapLookup(env)); err == nil || !strings.Contains(err.Error(), "NETUID") {
				t.Fatalf("NETUID=%s must fail boot with an actionable error, got %v", value, err)
			}
		})
	}
	for _, value := range []string{"0", "118", "2147483647"} {
		t.Run("valid_"+value, func(t *testing.T) {
			env := minimalEnv()
			env["NETUID"] = value
			cfg, err := Load(MapLookup(env))
			if err != nil {
				t.Fatalf("NETUID=%s must be accepted: %v", value, err)
			}
			// The CLA gate's int4 parameter is converted once, never narrowed.
			if got := cfg.Chain.NetuidInt32(); strconv.Itoa(int(got)) != value {
				t.Fatalf("NetuidInt32() = %d for NETUID=%s", got, value)
			}
		})
	}
}

func TestMissingPylonAuthFailsBoot(t *testing.T) {
	env := minimalEnv()
	delete(env, "PYLON_OPEN_ACCESS_TOKEN")
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("no pylon auth must fail boot")
	}

	// The identity pair is the alternative auth form.
	env["PYLON_IDENTITY_NAME"] = "relay"
	env["PYLON_IDENTITY_TOKEN"] = "id-token"
	if _, err := Load(MapLookup(env)); err != nil {
		t.Fatalf("identity pair must satisfy pylon auth: %v", err)
	}

	// Half a pair is no pair.
	delete(env, "PYLON_IDENTITY_TOKEN")
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("identity name without token must fail boot")
	}

	// A configured open-access token does not make a malformed identity pair
	// valid; Python's ChainConfig rejects the half-pair unconditionally.
	env = minimalEnv()
	env["PYLON_IDENTITY_NAME"] = "relay"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("identity name without token must fail even when open-access auth is set")
	}
}

func TestRoleValidation(t *testing.T) {
	env := minimalEnv()
	env["DITTO_ROLE"] = "relay"
	if _, err := Load(MapLookup(env)); err != nil {
		t.Fatalf("DITTO_ROLE=relay must be accepted: %v", err)
	}

	// The Python api_server also accepts "platform", but this binary IS the
	// relay: booting it with the platform role is a deploy error.
	for _, bad := range []string{"platform", "worker", "bogus"} {
		env["DITTO_ROLE"] = bad
		if _, err := Load(MapLookup(env)); err == nil {
			t.Errorf("DITTO_ROLE=%s must fail boot", bad)
		}
	}
}

func TestProxyEnabledRequiresOpenRouterKey(t *testing.T) {
	env := minimalEnv()
	env["DITTO_INFERENCE_PROXY_ENABLED"] = "true"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("enabled proxy without OPENROUTER_API_KEY must fail boot")
	}
	env["OPENROUTER_API_KEY"] = "sk-or-xxx"
	cfg, err := Load(MapLookup(env))
	if err != nil {
		t.Fatalf("enabled proxy with key must boot: %v", err)
	}
	if !cfg.Inference.Enabled {
		t.Fatal("proxy must be enabled")
	}
}

func TestConcurrencyHierarchyValidated(t *testing.T) {
	env := minimalEnv()
	env["DITTO_INFERENCE_TICKET_RPM"] = "50"
	env["DITTO_INFERENCE_VALIDATOR_RPM"] = "24" // ticket > validator
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("ticket > validator RPM must fail boot")
	}

	env = minimalEnv()
	env["DITTO_EMBEDDING_GLOBAL_RPM"] = "200000" // above the 100000 cap
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("rpm above cap must fail boot")
	}
}

func TestEmbeddingIdentityIsPinned(t *testing.T) {
	env := minimalEnv()
	env["DITTO_EMBEDDING_MODEL"] = "some/other-model"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("deviating embedding model must fail boot")
	}

	env = minimalEnv()
	env["DITTO_EMBEDDING_DIMENSIONS"] = "1024"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("deviating embedding dimensions must fail boot")
	}
}

func TestDSNPercentEncoding(t *testing.T) {
	p := PostgresConfig{
		Host: "db.internal", Port: 5432,
		User: "user@corp", Password: "p:ss/w rd", Database: "ditto",
	}
	dsn := p.DSN()
	want := "postgresql://user%40corp:p%3Ass%2Fw%20rd@db.internal:5432/ditto"
	if dsn != want {
		t.Fatalf("DSN encoding: got %q want %q", dsn, want)
	}
}

func TestPublicBaseURLTrailingSlashStripped(t *testing.T) {
	env := minimalEnv()
	env["DITTO_INFERENCE_PUBLIC_BASE_URL"] = "https://relay.heyditto.ai/"
	cfg, err := Load(MapLookup(env))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if cfg.Inference.PublicBaseURL != "https://relay.heyditto.ai" {
		t.Fatalf("trailing slash must be stripped: %q", cfg.Inference.PublicBaseURL)
	}

	env["DITTO_INFERENCE_PUBLIC_BASE_URL"] = "not-a-url"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("relative public base url must fail boot")
	}
	env["DITTO_INFERENCE_PUBLIC_BASE_URL"] = "https:relay.heyditto.ai"
	if _, err := Load(MapLookup(env)); err == nil {
		t.Fatal("public base url without a host must fail boot")
	}
}

func TestProviderURLsArePinnedCredentialBoundaries(t *testing.T) {
	tests := []struct {
		name  string
		key   string
		value string
	}{
		{name: "chat wrong host", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "https://example.com/api/v1/chat/completions"},
		{name: "chat plaintext", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "http://openrouter.ai/api/v1/chat/completions"},
		{name: "chat wrong path", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "https://openrouter.ai/api/v1/embeddings"},
		{name: "chat userinfo", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "https://user@openrouter.ai/api/v1/chat/completions"},
		{name: "chat query", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "https://openrouter.ai/api/v1/chat/completions?target=other"},
		{name: "chat alternate port", key: "DITTO_INFERENCE_UPSTREAM_URL", value: "https://openrouter.ai:444/api/v1/chat/completions"},
		{name: "embedding wrong host", key: "DITTO_EMBEDDING_UPSTREAM_URL", value: "https://example.com/api/v1/embeddings"},
		{name: "fallback wrong host", key: "DITTO_EMBEDDING_FALLBACK_URL", value: "https://example.com/v1/embeddings"},
		{name: "fallback wrong path", key: "DITTO_EMBEDDING_FALLBACK_URL", value: "https://api.perplexity.ai/api/v1/embeddings"},
		{name: "decision wrong host", key: "DITTO_DECISION_UPSTREAM_URL", value: "https://api.typesafe.ai/v1/systemone"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			env := minimalEnv()
			env[tc.key] = tc.value
			if _, err := Load(MapLookup(env)); err == nil {
				t.Fatalf("%s=%q must fail boot", tc.key, tc.value)
			}
		})
	}
}

func TestTraceConfigDisabledIgnoresSinks(t *testing.T) {
	cfg := mustLoad(t, map[string]string{})
	if cfg.Traces.Enabled || len(cfg.Traces.Sinks) != 0 {
		t.Fatalf("traces should be off by default: %+v", cfg.Traces)
	}
}

func TestTraceConfigHippiusInheritsPlatformCredentials(t *testing.T) {
	cfg := mustLoad(t, map[string]string{
		"INFERENCE_TRACE_ENABLED":                          "true",
		"INFERENCE_TRACE_SPOOL_DIR":                        "/var/tmp/traces",
		"INFERENCE_TRACE_SINKS":                            "hippius, backblaze",
		"HIPPIUS_ENDPOINT":                                 "https://eu-central-1.hippius.com",
		"HIPPIUS_REGION":                                   "decentralized",
		"HIPPIUS_ACCESS_KEY_ID":                            "hip_abc",
		"HIPPIUS_SECRET_ACCESS_KEY":                        "s3cr3t",
		"INFERENCE_TRACE_SINK_BACKBLAZE_ENDPOINT":          "https://s3.us-west-004.backblazeb2.com",
		"INFERENCE_TRACE_SINK_BACKBLAZE_REGION":            "us-west-004",
		"INFERENCE_TRACE_SINK_BACKBLAZE_BUCKET":            "ditto-subnet-traces",
		"INFERENCE_TRACE_SINK_BACKBLAZE_ACCESS_KEY_ID":     "004abc",
		"INFERENCE_TRACE_SINK_BACKBLAZE_SECRET_ACCESS_KEY": "K004xyz",
		"INFERENCE_TRACE_SINK_BACKBLAZE_REQUIRED":          "false",
	})
	if !cfg.Traces.Enabled || len(cfg.Traces.Sinks) != 2 {
		t.Fatalf("traces: %+v", cfg.Traces)
	}
	h := cfg.Traces.Sinks[0]
	if h.Name != "hippius" || h.Endpoint != "https://eu-central-1.hippius.com" || h.Region != "decentralized" ||
		h.Bucket != "ditto-subnet-traces" || h.AccessKeyID != "hip_abc" || h.SecretAccessKey != "s3cr3t" || !h.Required || !h.PathStyle {
		t.Fatalf("hippius sink: %+v", h)
	}
	b := cfg.Traces.Sinks[1]
	if b.Name != "backblaze" || b.Required || b.Region != "us-west-004" || b.AccessKeyID != "004abc" {
		t.Fatalf("backblaze sink: %+v", b)
	}
	if cfg.Traces.RotateBytes != 64<<20 || cfg.Traces.RotateInterval.Seconds() != 300 || !cfg.Traces.EmbeddingVectors {
		t.Fatalf("defaults: %+v", cfg.Traces)
	}
}

func TestTraceConfigEnabledFailsLoudlyWithoutSinkOrDir(t *testing.T) {
	_, err := Load(MapLookup(withBase(map[string]string{"INFERENCE_TRACE_ENABLED": "1"})))
	if err == nil {
		t.Fatalf("expected boot failure")
	}
	for _, want := range []string{"INFERENCE_TRACE_SPOOL_DIR", "INFERENCE_TRACE_SINKS"} {
		if !strings.Contains(err.Error(), want) {
			t.Fatalf("error should name %s: %v", want, err)
		}
	}
	_, err = Load(MapLookup(withBase(map[string]string{
		"INFERENCE_TRACE_ENABLED":   "1",
		"INFERENCE_TRACE_SPOOL_DIR": "/x",
		"INFERENCE_TRACE_SINKS":     "hippius",
		"HIPPIUS_ENDPOINT":          "https://eu-central-1.hippius.com",
		"HIPPIUS_ACCESS_KEY_ID":     "notahipkey",
		"HIPPIUS_SECRET_ACCESS_KEY": "s",
	})))
	if err == nil || !strings.Contains(err.Error(), "hip_") {
		t.Fatalf("non-Hippius key id must be refused for the hippius sink: %v", err)
	}
}

func withBase(extra map[string]string) map[string]string {
	env := minimalEnv()
	for k, v := range extra {
		env[k] = v
	}
	return env
}

func mustLoad(t *testing.T, extra map[string]string) *Config {
	t.Helper()
	cfg, err := Load(MapLookup(withBase(extra)))
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	return cfg
}

func TestDittoRouterDefaultsOffAndFailsClosed(t *testing.T) {
	cfg, err := Load(MapLookup(minimalEnv()))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if cfg.DittoRouter.Enabled || cfg.DittoRouter.RoutesLane(DittoRouterLaneCompetition) || cfg.DittoRouter.RoutesLane(DittoRouterLaneScreener) {
		t.Fatalf("ditto router must default off: %+v", cfg.DittoRouter)
	}
	if cfg.DittoRouter.URL != "https://inference.heyditto.ai/v1/chat/completions" || cfg.DittoRouter.OnBehalfOfHeader != "X-Ditto-On-Behalf-Of" {
		t.Fatalf("ditto router defaults: %+v", cfg.DittoRouter)
	}

	env := minimalEnv()
	env["DITTO_ROUTER_UPSTREAM_ENABLED"] = "true"
	if _, err := Load(MapLookup(env)); err == nil || !strings.Contains(err.Error(), "DITTO_ROUTER_API_KEY") {
		t.Fatalf("enabled without a key must fail boot, got %v", err)
	}
	env["DITTO_ROUTER_API_KEY"] = "dk_test"
	env["DITTO_ROUTER_UPSTREAM_URL"] = "https://evil.example/v1/chat/completions"
	if _, err := Load(MapLookup(env)); err == nil || !strings.Contains(err.Error(), "DITTO_ROUTER_UPSTREAM_URL") {
		t.Fatalf("foreign host must fail boot, got %v", err)
	}
	env["DITTO_ROUTER_UPSTREAM_URL"] = "https://pr-2725-api.heyditto.ai/v1/chat/completions"
	env["DITTO_ROUTER_LANES"] = "competition"
	if _, err := Load(MapLookup(env)); err == nil || !strings.Contains(err.Error(), "DITTO_ROUTER_COMPETITION_ACK") {
		t.Fatalf("competition lane without the acknowledgement must fail boot, got %v", err)
	}
	env["DITTO_ROUTER_COMPETITION_ACK"] = CompetitionAckValue
	env["DITTO_ROUTER_LANES"] = "screener, competition"
	cfg, err = Load(MapLookup(env))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if !cfg.DittoRouter.RoutesLane(DittoRouterLaneCompetition) || !cfg.DittoRouter.RoutesLane(DittoRouterLaneScreener) {
		t.Fatalf("both lanes should route: %+v", cfg.DittoRouter)
	}
	env["DITTO_ROUTER_LANES"] = "everything"
	if _, err := Load(MapLookup(env)); err == nil || !strings.Contains(err.Error(), "unknown lane") {
		t.Fatalf("unknown lane must fail boot, got %v", err)
	}
}

func TestInferenceTimeoutStaysInsideTheBrokerClientTimeout(t *testing.T) {
	for value, ok := range map[string]bool{"1": true, "90": true, "95": true, "96": false, "120": false, "0": false} {
		env := minimalEnv()
		env["DITTO_INFERENCE_TIMEOUT_SECONDS"] = value
		_, err := Load(MapLookup(env))
		if ok && err != nil {
			t.Fatalf("timeout %s must boot: %v", value, err)
		}
		if !ok && (err == nil || !strings.Contains(err.Error(), "DITTO_INFERENCE_TIMEOUT_SECONDS")) {
			t.Fatalf("timeout %s must fail boot naming the variable, got %v", value, err)
		}
	}
}
