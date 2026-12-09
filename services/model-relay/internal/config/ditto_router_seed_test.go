package config

import (
	"strings"
	"testing"
)

func baseRelayEnv() map[string]string {
	return map[string]string{
		"POSTGRES_USER":                "ditto",
		"POSTGRES_PASSWORD":            "secret",
		"POSTGRES_DB":                  "ditto",
		"PYLON_OPEN_ACCESS_TOKEN":      "tok",
		"DITTO_UPLOAD_PAYMENT_ADDRESS": "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
	}
}

func TestLoadDittoRouterSeedLaneWithDedicatedKeyAndURL(t *testing.T) {
	env := baseRelayEnv()
	env["DITTO_ROUTER_UPSTREAM_ENABLED"] = "true"
	env["DITTO_ROUTER_LANES"] = "seed"
	env["DITTO_ROUTER_SEED_UPSTREAM_URL"] = "https://router.heyditto.ai/v1/chat/completions"
	env["DITTO_ROUTER_SEED_API_KEY"] = "seed-only-key"

	cfg, err := Load(MapLookup(env))
	if err != nil {
		t.Fatalf("unexpected load error: %v", err)
	}
	if !cfg.DittoRouter.RoutesLane(DittoRouterLaneSeed) {
		t.Fatalf("expected seed lane to route")
	}
	if cfg.DittoRouter.RoutesLane(DittoRouterLaneCompetition) {
		t.Fatalf("unexpected competition lane routing")
	}
	seedCfg := cfg.DittoRouter.SeedConfig()
	if seedCfg.URL != "https://router.heyditto.ai/v1/chat/completions" || seedCfg.APIKey != "seed-only-key" {
		t.Fatalf("unexpected seed router config: %+v", seedCfg)
	}
}

func TestLoadDittoRouterSeedURLRejectsUntrustedHost(t *testing.T) {
	env := baseRelayEnv()
	env["DITTO_ROUTER_UPSTREAM_ENABLED"] = "true"
	env["DITTO_ROUTER_LANES"] = "seed"
	env["DITTO_ROUTER_SEED_API_KEY"] = "seed-only-key"
	env["DITTO_ROUTER_SEED_UPSTREAM_URL"] = "https://evil.example/v1/chat/completions"

	_, err := Load(MapLookup(env))
	if err == nil || !strings.Contains(err.Error(), "DITTO_ROUTER_SEED_UPSTREAM_URL") {
		t.Fatalf("expected seed URL host validation error, got %v", err)
	}
}
