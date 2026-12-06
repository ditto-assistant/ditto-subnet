package privatesurface

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func testProfile() Profile {
	return Profile{RewriteModel: "rewrite-v1", RewriteProvider: "provider-a", ValidatorModel: "validator-v1", ValidatorProvider: "provider-b"}
}

func TestProfileBindsModelAndRoute(t *testing.T) {
	p := testProfile()
	first, err := p.Digest()
	if err != nil {
		t.Fatal(err)
	}
	p.ValidatorProvider = "provider-c"
	second, _ := p.Digest()
	if first == second {
		t.Fatal("route not bound")
	}
	p.ValidatorModel = p.RewriteModel
	if _, err := p.Digest(); err == nil {
		t.Fatal("same model accepted")
	}
}

func fakeClient(t *testing.T, responder func(int, map[string]any) (int, any)) *Client {
	t.Helper()
	var mu sync.Mutex
	count := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer test-secret" {
			t.Error("missing auth")
		}
		raw, _ := io.ReadAll(r.Body)
		var request map[string]any
		if json.Unmarshal(raw, &request) != nil {
			t.Error("bad JSON")
		}
		provider := request["provider"].(map[string]any)
		if provider["zdr"] != true || provider["data_collection"] != "deny" || provider["allow_fallbacks"] != false || provider["require_parameters"] != true {
			t.Error("privacy/fallback contract lost")
		}
		if len(provider["only"].([]any)) != 1 {
			t.Error("route not exclusive")
		}
		mu.Lock()
		count++
		n := count
		mu.Unlock()
		status, payload := responder(n, request)
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(payload)
	}))
	t.Cleanup(server.Close)
	c, err := NewClient(testProfile(), "test-secret")
	if err != nil {
		t.Fatal(err)
	}
	c.url = server.URL
	c.retryDelay = 0
	return c
}

func completion(content string) any {
	return map[string]any{"id": "receipt-1", "model": "actual-v1", "provider": "actual-provider", "choices": []any{map[string]any{"finish_reason": "stop", "message": map[string]any{"content": content}}}, "usage": map[string]any{"prompt_tokens": 20, "completion_tokens": 10, "cost": 0.001}}
}

func TestRejectAndProviderFailureNeverReturnCandidate(t *testing.T) {
	for _, verdict := range []string{`{"accepted":false}`, `{"accepted":"true"}`, `{}`, `{"accepted":true,"explanation":"secret"}`, `{"accepted":false,"accepted":true}`, `{"accepted":true} {"accepted":true}`} {
		t.Run(verdict, func(t *testing.T) {
			c := fakeClient(t, func(n int, _ map[string]any) (int, any) {
				if n == 1 {
					return 200, completion(`{"text":"different text"}`)
				}
				return 200, completion(verdict)
			})
			after, _, err := c.RewriteOne(context.Background(), gen.PrivateSurfaceRequest{Text: "source"})
			if err == nil || after != "" || strings.Contains(err.Error(), "secret") {
				t.Fatal("invalid verdict accepted or leaked")
			}
		})
	}
	c := fakeClient(t, func(_ int, _ map[string]any) (int, any) { return 429, map[string]string{"error": "secret prompt"} })
	after, _, err := c.RewriteOne(context.Background(), gen.PrivateSurfaceRequest{Text: "source"})
	if err == nil || after != "" || strings.Contains(err.Error(), "secret") {
		t.Fatal("provider failure accepted or leaked")
	}
}

func TestExplicitPreservationIsNotMalformedResponseFallback(t *testing.T) {
	for _, content := range []string{`{"text":null}`, `{}`, `null`, `{"text":null,"extra":true}`, `{"text":null,"text":"changed"}`} {
		t.Run(content, func(t *testing.T) {
			calls := 0
			c := fakeClient(t, func(_ int, request map[string]any) (int, any) {
				calls++
				if request["model"] != "rewrite-v1" {
					t.Error("preservation must not invent an independent LLM judgment")
				}
				return 200, completion(content)
			})
			source := "Keep <EXACT> with intentional typoos."
			after, receipt, err := c.RewriteOne(context.Background(), gen.PrivateSurfaceRequest{Text: source, Protected: []string{"<EXACT>", "typoos"}})
			if content == `{"text":null}` {
				if err != nil || after != source || receipt.ValidationMethod != "exact-byte-identity-v1" || receipt.Rewrite.ID == "" || receipt.Validation.ID != "" {
					t.Fatalf("explicit preservation lost provenance: %v", err)
				}
			} else if err == nil || after != "" {
				t.Fatal("malformed output became implicit preservation")
			}
			if calls != 1 {
				t.Fatal("unexpected provider calls")
			}
		})
	}
}

func TestProduceNeverApprovesUnchangedArtifact(t *testing.T) {
	c := fakeClient(t, func(_ int, request map[string]any) (int, any) {
		if request["model"] == "validator-v1" {
			return 200, completion(`{"accepted":true}`)
		}
		messages := request["messages"].([]any)
		input := messages[1].(map[string]any)["content"].(string)
		var source map[string]any
		_ = json.Unmarshal([]byte(input), &source)
		out, _ := json.Marshal(map[string]any{"text": source["text"]})
		return 200, completion(string(out))
	})
	profile, _ := gen.ProfileForVersion("small", 13)
	base, err := gen.GenerateDatasetWithSurface(42, profile, 13, gen.SurfaceOptions{Salt: 42})
	if err != nil {
		t.Fatal(err)
	}
	data, receipt, err := c.Produce(context.Background(), base, 4)
	if err == nil || data != nil || receipt != nil {
		t.Fatal("unchanged dataset approved")
	}
}

func TestCheckedProbeRejectsHiddenAnswerBeforeJudge(t *testing.T) {
	calls := 0
	c := fakeClient(t, func(n int, request map[string]any) (int, any) {
		calls++
		return 200, completion(`{"text":"ZEBRA is the code."}`)
	})
	base := gen.DatasetArtifact{BenchVersion: 13, SurfaceSalt: 1, MemoryCases: []gen.ArtifactCase{{MemoryCase: protocol.MemoryCase{ID: "q", Question: "Find my code.", ExpectedAnswer: "ZEBRA"}}}}
	check, err := gen.PrivateCandidateCheck(base)
	if err != nil {
		t.Fatal(err)
	}
	req := gen.PrivateSurfaceRequest{Location: "q", Text: "Find my code."}
	if _, _, err := c.ProbeChecked(context.Background(), req, nil); err == nil || calls != 0 {
		t.Fatal("unchecked probe called provider")
	}
	if _, _, err := c.ProbeChecked(context.Background(), req, check); err != errProtected || calls != 1 {
		t.Fatal("probe omitted global check or called judge on rejected text")
	}
}

func TestTransientProviderRetriesShareTheCandidateBudget(t *testing.T) {
	for _, status := range []int{429, 502, 503, 504, 401, 404} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			calls := 0
			c := fakeClient(t, func(_ int, _ map[string]any) (int, any) {
				calls++
				return status, map[string]string{"error": "PRIVATE provider detail"}
			})
			base := gen.DatasetArtifact{BenchVersion: 13, SurfaceSalt: 1, ToolCases: []protocol.ToolCase{{ID: "t", Prompt: "source text"}}}
			data, receipt, err := c.Produce(context.Background(), base, 1)
			want := maxSurfaceAttempts
			if status == 401 || status == 404 {
				want = 1
			}
			if err == nil || data != nil || receipt != nil || calls != want || strings.Contains(err.Error(), "PRIVATE") {
				t.Fatalf("retry boundary: calls=%d err=%v", calls, err)
			}
		})
	}
}

func TestTransientRecoveryStillRequiresSemanticValidation(t *testing.T) {
	calls := 0
	c := fakeClient(t, func(n int, request map[string]any) (int, any) {
		calls++
		if n == 1 {
			return 503, nil
		}
		if request["model"] == "validator-v1" {
			return 200, completion(`{"accepted":true}`)
		}
		return 200, completion(`{"text":"Please consider the source text."}`)
	})
	base := gen.DatasetArtifact{BenchVersion: 13, SurfaceSalt: 1, ToolCases: []protocol.ToolCase{{ID: "t", Prompt: "source text"}}}
	data, raw, err := c.Produce(context.Background(), base, 1)
	if err != nil || len(data) == 0 || calls != 3 {
		t.Fatalf("recovery failed: calls=%d err=%v", calls, err)
	}
	var receipt Receipt
	if json.Unmarshal(raw, &receipt) != nil || len(receipt.Surfaces[0].RejectedReasons) != 1 {
		t.Fatal("transient failure not recorded")
	}
}

func TestTruncatedOutputRecoveryIsBoundedAndValidated(t *testing.T) {
	for _, recoverAfterFirst := range []bool{false, true} {
		calls, validations := 0, 0
		c := fakeClient(t, func(n int, request map[string]any) (int, any) {
			calls++
			if !recoverAfterFirst || n == 1 {
				out := completion(`{"text":"TRUNCATED must never be accepted"}`).(map[string]any)
				out["choices"].([]any)[0].(map[string]any)["finish_reason"] = "length"
				return 200, out
			}
			if request["model"] == "validator-v1" {
				validations++
				return 200, completion(`{"accepted":true}`)
			}
			return 200, completion(`{"text":"Please consider the source text."}`)
		})
		base := gen.DatasetArtifact{BenchVersion: 13, SurfaceSalt: 1, ToolCases: []protocol.ToolCase{{ID: "t", Prompt: "source text"}}}
		data, raw, err := c.Produce(context.Background(), base, 1)
		if recoverAfterFirst {
			if err != nil || calls != 3 || validations != 1 || strings.Contains(string(data), "TRUNCATED") {
				t.Fatalf("invalid recovery: calls=%d validations=%d err=%v", calls, validations, err)
			}
			var receipt Receipt
			if json.Unmarshal(raw, &receipt) != nil || len(receipt.Surfaces[0].RejectedReasons) != 1 {
				t.Fatal("truncation rejection was not recorded")
			}
		} else if err == nil || calls != maxSurfaceAttempts || data != nil || raw != nil {
			t.Fatalf("truncation bypassed retry boundary: calls=%d err=%v", calls, err)
		}
	}
}
