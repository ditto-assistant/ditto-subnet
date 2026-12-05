package enclaveattest

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func sampleReport() protocol.ScoreReport {
	return protocol.ScoreReport{
		RunID:              "run-enclave-001",
		Seed:               4935166585897398224,
		Composite:          0.7425,
		CompositeStderr:    0.0185,
		ToolMean:           0.81,
		MemoryMean:         0.675,
		N:                  350,
		BaseEvidenceSHA256: strings.Repeat("a", 64),
		Details: &protocol.RunDetails{
			BenchVersion:  18,
			DatasetSHA256: strings.Repeat("b", 64),
		},
	}
}

func sampleInputs(scoreSHA string) CommitmentInputs {
	return CommitmentInputs{
		BenchVersion:          18,
		AgentID:               "f8797182-374d-4ab4-8c18-405fd2f16b54",
		ScreenedImageSHA256:   strings.Repeat("1", 64),
		DatasetSHA256:         strings.Repeat("b", 64),
		DuelingSliceSHA256:    strings.Repeat("2", 64),
		Seed:                  "4935166585897398224",
		EgressPolicySHA256:    strings.Repeat("3", 64),
		RelayReceiptSetSHA256: strings.Repeat("4", 64),
		ScoreReportSHA256:     scoreSHA,
	}
}

func TestCommitmentGoldenAndSensitivity(t *testing.T) {
	report := sampleReport()
	scoreSHA, err := ComputeScoreReportSHA256(report)
	if err != nil {
		t.Fatalf("ComputeScoreReportSHA256: %v", err)
	}
	in := sampleInputs(scoreSHA)
	c1, hex1, err := ComputeCommitment(in)
	if err != nil {
		t.Fatalf("ComputeCommitment: %v", err)
	}
	const (
		expectedScoreSHA      = "abe38812c1f1cedb9853ef09d934e67ff778e4112b94191763a91c25c4b5a4e2"
		expectedCommitmentSHA = "dab2e0682dc793c8728d37a408241ff077c2c40764b1376bd8176db87d902056"
	)
	if scoreSHA != expectedScoreSHA {
		t.Fatalf("score_sha256 drift: got %s want %s", scoreSHA, expectedScoreSHA)
	}
	if hex1 != expectedCommitmentSHA {
		t.Fatalf("commitment_sha256 drift: got %s want %s", hex1, expectedCommitmentSHA)
	}

	// Re-running is deterministic.
	c2, hex2, err := ComputeCommitment(in)
	if err != nil || c1 != c2 || hex1 != hex2 {
		t.Fatalf("commitment not deterministic: %s vs %s", hex1, hex2)
	}

	// Mutating any single field must change the commitment hash.
	mutations := []struct {
		name string
		fn   func(*CommitmentInputs)
	}{
		{"bench_version", func(x *CommitmentInputs) { x.BenchVersion = 19 }},
		{"agent_id", func(x *CommitmentInputs) { x.AgentID = "other" }},
		{"image", func(x *CommitmentInputs) { x.ScreenedImageSHA256 = strings.Repeat("9", 64) }},
		{"dataset", func(x *CommitmentInputs) { x.DatasetSHA256 = strings.Repeat("9", 64) }},
		{"slice", func(x *CommitmentInputs) { x.DuelingSliceSHA256 = strings.Repeat("9", 64) }},
		{"seed", func(x *CommitmentInputs) { x.Seed = "42" }},
		{"egress", func(x *CommitmentInputs) { x.EgressPolicySHA256 = strings.Repeat("9", 64) }},
		{"relay", func(x *CommitmentInputs) { x.RelayReceiptSetSHA256 = strings.Repeat("9", 64) }},
		{"score", func(x *CommitmentInputs) { x.ScoreReportSHA256 = strings.Repeat("9", 64) }},
	}
	for _, m := range mutations {
		cp := in
		m.fn(&cp)
		_, mutated, err := ComputeCommitment(cp)
		if err != nil {
			t.Fatalf("mutation %s errored: %v", m.name, err)
		}
		if mutated == hex1 {
			t.Fatalf("mutation %s did not change commitment", m.name)
		}
	}
}

func TestRelayReceiptSetCanonicalOrderAndDedup(t *testing.T) {
	a := ComputeRelayReceiptSetSHA256([]string{"bbb", "aaa", "BBB"})
	b := ComputeRelayReceiptSetSHA256([]string{"aaa", "bbb"})
	if a != b {
		t.Fatalf("expected canonical deduped digest match: %s != %s", a, b)
	}
}

func TestAttachEvidenceOverCathedralHTTPAndMismatchRefusal(t *testing.T) {
	var nonce [32]byte
	for i := range nonce {
		nonce[i] = byte(i + 1)
	}

	corruptReportData := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/v1/sandboxes/sbx-ded-1/attestation" {
			http.Error(w, "not found", http.StatusNotFound)
			return
		}
		var req map[string]string
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "bad json", http.StatusBadRequest)
			return
		}
		if req["report_data_mode"] != "verbatim" {
			http.Error(w, "expected verbatim mode", http.StatusUnprocessableEntity)
			return
		}
		rd, err := hex.DecodeString(req["report_data_hex"])
		if err != nil || len(rd) != 64 {
			http.Error(w, "bad report_data_hex", http.StatusUnprocessableEntity)
			return
		}
		rawReport := make([]byte, sevSNPReportMinBytes)
		if corruptReportData {
			rd[0] ^= 0xff
		}
		copy(rawReport[sevSNPReportDataStart:sevSNPReportDataEnd], rd)
		_ = json.NewEncoder(w).Encode(AttestationResponse{
			ReportB64:   base64.StdEncoding.EncodeToString(rawReport),
			Measurement: strings.Repeat("c", 96),
			HotelID:     "ditto-sn118-hotel-1",
			SandboxID:   "sbx-ded-1",
			GeneratedAt: "2026-12-05T19:00:00Z",
		})
	}))
	defer srv.Close()

	att := &CathedralHTTPAttestor{
		BaseURL:   srv.URL,
		SandboxID: "sbx-ded-1",
		HotelID:   "ditto-sn118-hotel-1",
		Client:    srv.Client(),
	}
	report := sampleReport()
	in := sampleInputs("")
	got, err := AttachEvidence(context.Background(), att, report, in, &nonce)
	if err != nil {
		t.Fatalf("AttachEvidence: %v", err)
	}
	ev := got.Details.EnclaveAttestation
	if ev == nil {
		t.Fatal("expected EnclaveAttestation to be attached")
	}
	if ev.Schema != protocol.EnclaveAttestationSchema {
		t.Fatalf("unexpected schema %q", ev.Schema)
	}
	if ev.ReportDataHex != ev.CommitmentSHA256+ev.NonceHex {
		t.Fatalf("report_data_hex mismatch: %s", ev.ReportDataHex)
	}

	// Tampered REPORT_DATA echoed by hotel must fail closed.
	corruptReportData = true
	if _, err := AttachEvidence(context.Background(), att, sampleReport(), in, &nonce); err == nil {
		t.Fatal("expected mismatch error when hotel echoes wrong REPORT_DATA")
	}
}

func TestAttachEvidenceRejectsMissingGeneratedAt(t *testing.T) {
	var nonce [32]byte
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req map[string]string
		_ = json.NewDecoder(r.Body).Decode(&req)
		rd, _ := hex.DecodeString(req["report_data_hex"])
		rawReport := make([]byte, sevSNPReportMinBytes)
		copy(rawReport[sevSNPReportDataStart:sevSNPReportDataEnd], rd)
		_ = json.NewEncoder(w).Encode(AttestationResponse{
			ReportB64:   base64.StdEncoding.EncodeToString(rawReport),
			Measurement: strings.Repeat("c", 96),
			HotelID:     "ditto-sn118-hotel-1",
			SandboxID:   "sbx-ded-1",
			GeneratedAt: "   ",
		})
	}))
	defer srv.Close()

	att := &CathedralHTTPAttestor{
		BaseURL:   srv.URL,
		SandboxID: "sbx-ded-1",
		HotelID:   "ditto-sn118-hotel-1",
		Client:    srv.Client(),
	}
	if _, err := AttachEvidence(context.Background(), att, sampleReport(), sampleInputs(""), &nonce); err == nil {
		t.Fatal("expected error when hotel omits generated_at")
	}
}

func TestComputeScoreReportSHA256HTMLEscapingGolden(t *testing.T) {
	report := sampleReport()
	report.RunID = "run-a&b<c>d\u2028\u2029"
	got, err := ComputeScoreReportSHA256(report)
	if err != nil {
		t.Fatalf("ComputeScoreReportSHA256: %v", err)
	}
	const want = "7332cfb924d26de7426c683ea0cd9abce5499e63e380af6cf674513a06d17bbe"
	if got != want {
		t.Fatalf("html-escaped score_sha256 drift: got %s want %s", got, want)
	}
}
