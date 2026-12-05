// Package enclaveattest computes the canonical SN118 scoring commitment and
// requests fresh AMD SEV-SNP REPORT_DATA attestations from a Dedicated
// Cathedral hotel.
package enclaveattest

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// CommitmentInputs are the exact execution artifacts bound into the first 32
// bytes of AMD SEV-SNP REPORT_DATA. Every hash must be 64 lowercase hex chars
// (except DuelingSliceSHA256, which may be empty below bench v16).
type CommitmentInputs struct {
	BenchVersion          int
	AgentID               string
	ScreenedImageSHA256   string
	DatasetSHA256         string
	DuelingSliceSHA256    string
	Seed                  string
	EgressPolicySHA256    string
	RelayReceiptSetSHA256 string
	ScoreReportSHA256     string
}

type canonicalCommitmentPayload struct {
	AgentID               string `json:"agent_id"`
	BenchVersion          int    `json:"bench_version"`
	DatasetSHA256         string `json:"dataset_sha256"`
	Domain                string `json:"domain"`
	DuelingSliceSHA256    string `json:"dueling_slice_sha256"`
	EgressPolicySHA256    string `json:"egress_policy_sha256"`
	RelayReceiptSetSHA256 string `json:"relay_receipt_set_sha256"`
	ScoreReportSHA256     string `json:"score_report_sha256"`
	ScreenedImageSHA256   string `json:"screened_image_sha256"`
	Seed                  string `json:"seed"`
}

type canonicalScorePayload struct {
	BaseEvidenceSHA256   string `json:"base_evidence_sha256"`
	BenchVersion         int    `json:"bench_version"`
	CompositeMicros      int64  `json:"composite_micros"`
	CompositeStderrMicro int64  `json:"composite_stderr_micros"`
	DatasetSHA256        string `json:"dataset_sha256"`
	Domain               string `json:"domain"`
	MemoryMeanMicros     int64  `json:"memory_mean_micros"`
	N                    int    `json:"n"`
	RunID                string `json:"run_id"`
	Seed                 string `json:"seed"`
	ToolMeanMicros       int64  `json:"tool_mean_micros"`
}

const scoreDigestDomain = "ditto.sn118.score_report_summary.v1"
const relayDigestDomain = "ditto.sn118.relay_receipt_set.v1"

func isLowerHex64(s string) bool {
	if len(s) != 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')) {
			return false
		}
	}
	return true
}

func scaleMicros(v float64) (int64, error) {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return 0, fmt.Errorf("non-finite float %v", v)
	}
	return int64(math.Round(v * 1_000_000)), nil
}

// ComputeScoreReportSHA256 hashes the deterministic micro-scaled core fields
// of a ScoreReport so Go and Python produce byte-identical digests without
// float formatting ambiguity. EnclaveAttestation itself is excluded.
func ComputeScoreReportSHA256(report protocol.ScoreReport) (string, error) {
	if strings.TrimSpace(report.RunID) == "" {
		return "", fmt.Errorf("score report missing run_id")
	}
	compMicros, err := scaleMicros(report.Composite)
	if err != nil {
		return "", fmt.Errorf("composite: %w", err)
	}
	stderrMicros, err := scaleMicros(report.CompositeStderr)
	if err != nil {
		return "", fmt.Errorf("composite_stderr: %w", err)
	}
	toolMicros, err := scaleMicros(report.ToolMean)
	if err != nil {
		return "", fmt.Errorf("tool_mean: %w", err)
	}
	memMicros, err := scaleMicros(report.MemoryMean)
	if err != nil {
		return "", fmt.Errorf("memory_mean: %w", err)
	}
	benchVersion := 0
	datasetSHA := ""
	if report.Details != nil {
		benchVersion = report.Details.BenchVersion
		datasetSHA = strings.ToLower(strings.TrimSpace(report.Details.DatasetSHA256))
	}
	payload := canonicalScorePayload{
		BaseEvidenceSHA256:   strings.ToLower(strings.TrimSpace(report.BaseEvidenceSHA256)),
		BenchVersion:         benchVersion,
		CompositeMicros:      compMicros,
		CompositeStderrMicro: stderrMicros,
		DatasetSHA256:        datasetSHA,
		Domain:               scoreDigestDomain,
		MemoryMeanMicros:     memMicros,
		N:                    report.N,
		RunID:                report.RunID,
		Seed:                 strconv.FormatInt(report.Seed, 10),
		ToolMeanMicros:       toolMicros,
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return "", fmt.Errorf("marshal canonical score payload: %w", err)
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// ComputeRelayReceiptSetSHA256 computes a deterministic digest over a sorted,
// deduplicated set of signed relay receipt digests (or canonical accounting
// tokens when individual receipts are aggregated).
func ComputeRelayReceiptSetSHA256(receiptDigests []string) string {
	cleaned := make([]string, 0, len(receiptDigests))
	for _, d := range receiptDigests {
		t := strings.ToLower(strings.TrimSpace(d))
		if t != "" {
			cleaned = append(cleaned, t)
		}
	}
	sort.Strings(cleaned)
	unique := make([]string, 0, len(cleaned))
	for _, d := range cleaned {
		if len(unique) == 0 || unique[len(unique)-1] != d {
			unique = append(unique, d)
		}
	}
	body, _ := json.Marshal(struct {
		Domain   string   `json:"domain"`
		Receipts []string `json:"receipts"`
	}{
		Domain:   relayDigestDomain,
		Receipts: unique,
	})
	sum := sha256.Sum256(body)
	return hex.EncodeToString(sum[:])
}

// ComputeCommitment returns the 32-byte domain-separated SHA-256 commitment
// binding image, dataset, dueling slice, seed, egress policy, relay receipts,
// and canonical score report.
func ComputeCommitment(in CommitmentInputs) ([32]byte, string, error) {
	if in.BenchVersion <= 0 {
		return [32]byte{}, "", fmt.Errorf("bench_version must be positive")
	}
	if strings.TrimSpace(in.Seed) == "" {
		return [32]byte{}, "", fmt.Errorf("seed is required")
	}
	img := strings.ToLower(strings.TrimSpace(in.ScreenedImageSHA256))
	ds := strings.ToLower(strings.TrimSpace(in.DatasetSHA256))
	slice := strings.ToLower(strings.TrimSpace(in.DuelingSliceSHA256))
	egress := strings.ToLower(strings.TrimSpace(in.EgressPolicySHA256))
	relay := strings.ToLower(strings.TrimSpace(in.RelayReceiptSetSHA256))
	score := strings.ToLower(strings.TrimSpace(in.ScoreReportSHA256))

	for name, val := range map[string]string{
		"screened_image_sha256":    img,
		"dataset_sha256":           ds,
		"egress_policy_sha256":     egress,
		"relay_receipt_set_sha256": relay,
		"score_report_sha256":      score,
	} {
		if !isLowerHex64(val) {
			return [32]byte{}, "", fmt.Errorf("%s must be 64 lowercase hex chars", name)
		}
	}
	if slice != "" && !isLowerHex64(slice) {
		return [32]byte{}, "", fmt.Errorf("dueling_slice_sha256 must be empty or 64 lowercase hex chars")
	}

	payload := canonicalCommitmentPayload{
		AgentID:               strings.TrimSpace(in.AgentID),
		BenchVersion:          in.BenchVersion,
		DatasetSHA256:         ds,
		Domain:                protocol.EnclaveCommitmentDomain,
		DuelingSliceSHA256:    slice,
		EgressPolicySHA256:    egress,
		RelayReceiptSetSHA256: relay,
		ScoreReportSHA256:     score,
		ScreenedImageSHA256:   img,
		Seed:                  strings.TrimSpace(in.Seed),
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return [32]byte{}, "", fmt.Errorf("marshal commitment payload: %w", err)
	}
	sum := sha256.Sum256(raw)
	return sum, hex.EncodeToString(sum[:]), nil
}

// BuildReportData constructs the 64-byte AMD SEV-SNP REPORT_DATA value as
// commitment_32B || nonce_32B.
func BuildReportData(commitment [32]byte, nonce [32]byte) ([64]byte, string) {
	var out [64]byte
	copy(out[:32], commitment[:])
	copy(out[32:], nonce[:])
	return out, hex.EncodeToString(out[:])
}
