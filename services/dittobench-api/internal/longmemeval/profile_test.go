package longmemeval

import (
	"strings"
	"testing"
)

func TestProfileValidationFailsClosed(t *testing.T) {
	base := loadTestProfile(t)
	tests := map[string]func(*Profile){
		"schema":                 func(p *Profile) { p.SchemaVersion++ },
		"empty revision":         func(p *Profile) { p.Revision = "" },
		"empty dataset revision": func(p *Profile) { p.DatasetRevision = " " },
		"wrong bench":            func(p *Profile) { p.BenchVersion = 8 },
		"uppercase digest":       func(p *Profile) { p.DatasetSHA256 = strings.ToUpper(p.DatasetSHA256) },
		"short digest":           func(p *Profile) { p.DatasetSHA256 = "abc" },
		"selector":               func(p *Profile) { p.SelectorRevision += "-unknown" },
		"one case":               func(p *Profile) { p.CasesPerCapability = 1 },
		"no providers":           func(p *Profile) { p.Providers = nil },
		"duplicate lane":         func(p *Profile) { p.Providers[1].Lane = p.Providers[0].Lane },
		"empty lane":             func(p *Profile) { p.Providers[0].Lane = "" },
		"empty provider":         func(p *Profile) { p.Providers[0].Provider = "" },
		"empty profile":          func(p *Profile) { p.Providers[0].ProfileRevision = "" },
		"empty model":            func(p *Profile) { p.Providers[0].Model = "" },
		"zero requests":          func(p *Profile) { p.Providers[0].MaxRequests = 0 },
		"zero prompt":            func(p *Profile) { p.Providers[0].MaxPromptTokens = 0 },
		"zero completion":        func(p *Profile) { p.Providers[0].MaxCompletionTokens = 0 },
		"zero total":             func(p *Profile) { p.Providers[0].MaxTotalTokens = 0 },
		"zero cost":              func(p *Profile) { p.Providers[0].MaxCostUSDmicros = 0 },
		"prompt above total":     func(p *Profile) { p.Providers[0].MaxPromptTokens = p.Providers[0].MaxTotalTokens + 1 },
		"completion above total": func(p *Profile) { p.Providers[0].MaxCompletionTokens = p.Providers[0].MaxTotalTokens + 1 },
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := base
			changed.Providers = append([]ProviderPolicy(nil), base.Providers...)
			mutate(&changed)
			if err := changed.Validate(); err == nil {
				t.Fatal("invalid profile accepted")
			}
		})
	}
}
