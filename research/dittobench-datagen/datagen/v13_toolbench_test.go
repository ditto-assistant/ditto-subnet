package datagen

import (
	"regexp"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func genV13(t *testing.T, seed int64, n int) []protocol.ToolCase {
	t.Helper()
	return v13CasesForSize(t, seed, n)
}

// bakedPoolValues are the v8..v12 setter pools a phrase table could bake
// (#1580): model slugs and chat fonts may appear in no v13 prompt at all; the
// five-colour accent pool may appear in no prompt that sets an accent (a font
// family such as "Crimson Text" legitimately contains a colour word).
var bakedPoolValues, bakedAccentValues = func() ([]*regexp.Regexp, []*regexp.Regexp) {
	compile := func(pools ...[]string) []*regexp.Regexp {
		var out []*regexp.Regexp
		for _, pool := range pools {
			for _, v := range pool {
				out = append(out, regexp.MustCompile(`(?i)\b`+regexp.QuoteMeta(v)+`\b`))
			}
		}
		return out
	}
	return compile(models, chatFonts), compile(accentColors)
}()

func setsAccent(tc protocol.ToolCase) bool {
	for _, spec := range tc.ExpectedTools {
		if spec.Name == "set_accent_color" {
			return true
		}
	}
	return false
}

// carriesNumber mirrors the scorer's number-token containment: the value must
// not be attached to another digit, separator, or sign on either side.
func carriesNumber(text, num string) bool {
	for i := 0; ; {
		j := strings.Index(text[i:], num)
		if j < 0 {
			return false
		}
		j += i
		attached := func(b byte) bool { return (b >= '0' && b <= '9') || b == '.' || b == ',' || b == '-' || b == '+' }
		before := j == 0 || !attached(text[j-1])
		after := j+len(num) >= len(text) || !attached(text[j+len(num)])
		if before && after {
			return true
		}
		i = j + 1
	}
}

// TestV13PublicProfileQuotas pins the small/medium quotas and the
// world_theme_discover_set cap at every public run size (the cap must hold
// even when the discovery quota is already spent).
func TestV13PublicProfileQuotas(t *testing.T) {
	t.Parallel()
	for _, profile := range []struct {
		n                               int
		discovery, decoyMin, unexpected int
	}{{6, 1, 1, 0}, {48, 3, 5, 2}} {
		// Quota asserts hold on the twenty qualification seeds; the theme cap is
		// checked across forty (the surplus path is seed-rare).
		for seed := int64(1); seed <= 40; seed++ {
			cases := genV13(t, seed, profile.n)
			discovery, decoy, unexpected, theme := 0, 0, 0, 0
			for _, tc := range cases {
				switch {
				case v13DiscoveryFamily(tc.Category):
					discovery++
				case IsDecoyCorrect(tc.Category):
					decoy++
				case v13IsUnexpectedFamily(tc.Category):
					unexpected++
				case tc.Category == "world_theme_discover_set":
					theme++
				}
			}
			if seed <= 20 && (discovery != profile.discovery || decoy < profile.decoyMin || unexpected != profile.unexpected) {
				t.Errorf("n=%d seed %d: discovery=%d decoy=%d unexpected=%d, want %d/>=%d/%d", profile.n, seed, discovery, decoy, unexpected, profile.discovery, profile.decoyMin, profile.unexpected)
			}
			if theme > v13WorldThemeCap {
				t.Errorf("n=%d seed %d: world_theme_discover_set=%d, want <= %d", profile.n, seed, theme, v13WorldThemeCap)
			}
		}
	}
}

// TestV13ThemeCapHoldsWhenQuotaIsSpent drives the surplus path directly: a
// run whose legacy theme family exceeds cap + discovery quota must still end at
// the cap, with the surplus converted rather than left standing.
func TestV13ThemeCapHoldsWhenQuotaIsSpent(t *testing.T) {
	const n = 48
	seed := int64(7)
	cases := freshV13Cases(t, seed, n) // mutated below, so not the shared cache
	quota := v13QuotaFor(n)
	// Force well over cap + quota theme cases onto ordinary convertible slots.
	forced := 0
	for i := range cases {
		if cases[i].Category == "world_theme_discover_set" || len(cases[i].ExpectedTools) == 0 || IsResultUsage(cases[i].Category) {
			continue
		}
		if forced >= v13WorldThemeCap+quota.Discovery+quota.Decoy+quota.Unexpected+2 {
			break
		}
		cases[i].Category = "world_theme_discover_set"
		cases[i].PrerequisitePairs = nil
		forced++
	}
	applyV13ToolBench(seed, cases)
	theme := 0
	for _, tc := range cases {
		if tc.Category == "world_theme_discover_set" {
			theme++
		}
	}
	if theme > v13WorldThemeCap {
		t.Fatalf("world_theme_discover_set=%d after forcing %d, want <= %d", theme, forced, v13WorldThemeCap)
	}
}
