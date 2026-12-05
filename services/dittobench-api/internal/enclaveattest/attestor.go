package enclaveattest

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	// sevSNPReportMinBytes is the minimum size of an AMD SEV-SNP v2/v3
	// attestation report (1184 bytes).
	sevSNPReportMinBytes  = 1184
	sevSNPReportDataStart = 0x50
	sevSNPReportDataEnd   = 0x90
	defaultHTTPTimeout    = 30 * time.Second
	userAgent             = "dittobench-enclave-attest/1.0"
)

// AttestationResponse is the payload returned by a Dedicated Cathedral hotel
// for POST /v1/sandboxes/{sandbox_id}/attestation.
type AttestationResponse struct {
	ReportB64   string `json:"report_b64"`
	Measurement string `json:"measurement"`
	HotelID     string `json:"hotel_id,omitempty"`
	SandboxID   string `json:"sandbox_id,omitempty"`
	GeneratedAt string `json:"generated_at"`
}

// Attestor obtains a chip-signed AMD SEV-SNP attestation report bound to
// verbatim 64-byte REPORT_DATA.
type Attestor interface {
	Attest(ctx context.Context, reportDataHex string) (AttestationResponse, error)
}

// CathedralHTTPAttestor calls Cathedral's Dedicated Hotel per-sandbox
// attestation route: POST /v1/sandboxes/{sandbox_id}/attestation with
// report_data_mode="verbatim".
type CathedralHTTPAttestor struct {
	BaseURL    string
	SandboxID  string
	HotelID    string
	APIKeyFile string
	Client     *http.Client
}

func (a *CathedralHTTPAttestor) readKey() (string, error) {
	if strings.TrimSpace(a.APIKeyFile) == "" {
		return "", nil
	}
	raw, err := os.ReadFile(a.APIKeyFile)
	if err != nil {
		return "", fmt.Errorf("read cathedral api key file: %w", err)
	}
	key := strings.TrimSpace(string(raw))
	if key == "" {
		return "", fmt.Errorf("cathedral api key file is empty")
	}
	return key, nil
}

// Attest requests a verbatim 64-byte REPORT_DATA attestation from the dedicated hotel.
func (a *CathedralHTTPAttestor) Attest(ctx context.Context, reportDataHex string) (AttestationResponse, error) {
	if len(reportDataHex) != 128 {
		return AttestationResponse{}, fmt.Errorf("report_data_hex must be 128 hex chars")
	}
	if strings.TrimSpace(a.BaseURL) == "" || strings.TrimSpace(a.SandboxID) == "" {
		return AttestationResponse{}, fmt.Errorf("cathedral attestor requires base URL and sandbox ID")
	}
	key, err := a.readKey()
	if err != nil {
		return AttestationResponse{}, err
	}
	body, err := json.Marshal(map[string]string{
		"report_data_hex":  strings.ToLower(reportDataHex),
		"report_data_mode": "verbatim",
	})
	if err != nil {
		return AttestationResponse{}, fmt.Errorf("marshal attest request: %w", err)
	}
	endpoint := strings.TrimRight(a.BaseURL, "/") + "/v1/sandboxes/" + a.SandboxID + "/attestation"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return AttestationResponse{}, fmt.Errorf("build attest request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", userAgent)
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	client := a.Client
	if client == nil {
		client = &http.Client{Timeout: defaultHTTPTimeout}
	}
	resp, err := client.Do(req)
	if err != nil {
		return AttestationResponse{}, fmt.Errorf("attest request failed: %w", err)
	}
	defer resp.Body.Close()
	rawResp, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return AttestationResponse{}, fmt.Errorf("read attest response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return AttestationResponse{}, fmt.Errorf("attest endpoint returned HTTP %d", resp.StatusCode)
	}
	var parsed AttestationResponse
	if err := json.Unmarshal(rawResp, &parsed); err != nil {
		return AttestationResponse{}, fmt.Errorf("decode attest response: %w", err)
	}
	if parsed.HotelID == "" {
		parsed.HotelID = a.HotelID
	}
	if parsed.SandboxID == "" {
		parsed.SandboxID = a.SandboxID
	}
	return parsed, nil
}

// AttachEvidence computes the canonical commitment for report + inputs,
// requests a fresh SEV-SNP attestation bound to commitment || nonce, verifies
// the returned report carries the exact REPORT_DATA bytes, and attaches the
// evidence to report.Details.EnclaveAttestation.
func AttachEvidence(
	ctx context.Context,
	attestor Attestor,
	report protocol.ScoreReport,
	inputs CommitmentInputs,
	nonce *[32]byte,
) (protocol.ScoreReport, error) {
	if attestor == nil {
		return protocol.ScoreReport{}, fmt.Errorf("attestor is required")
	}
	if report.Details == nil {
		return protocol.ScoreReport{}, fmt.Errorf("score report lacks details")
	}
	scoreSHA, err := ComputeScoreReportSHA256(report)
	if err != nil {
		return protocol.ScoreReport{}, fmt.Errorf("hash score report: %w", err)
	}
	inputs.ScoreReportSHA256 = scoreSHA
	commitment, commitmentHex, err := ComputeCommitment(inputs)
	if err != nil {
		return protocol.ScoreReport{}, fmt.Errorf("compute enclave commitment: %w", err)
	}

	var nonceBytes [32]byte
	if nonce != nil {
		nonceBytes = *nonce
	} else if _, err := rand.Read(nonceBytes[:]); err != nil {
		return protocol.ScoreReport{}, fmt.Errorf("generate attestation nonce: %w", err)
	}
	reportData, reportDataHex := BuildReportData(commitment, nonceBytes)

	resp, err := attestor.Attest(ctx, reportDataHex)
	if err != nil {
		return protocol.ScoreReport{}, fmt.Errorf("request enclave attestation: %w", err)
	}
	rawReport, err := base64.StdEncoding.DecodeString(strings.TrimSpace(resp.ReportB64))
	if err != nil {
		return protocol.ScoreReport{}, fmt.Errorf("decode report_b64: %w", err)
	}
	if len(rawReport) < sevSNPReportMinBytes {
		return protocol.ScoreReport{}, fmt.Errorf("sev-snp report too short: %d bytes", len(rawReport))
	}
	if !bytes.Equal(rawReport[sevSNPReportDataStart:sevSNPReportDataEnd], reportData[:]) {
		return protocol.ScoreReport{}, fmt.Errorf("sev-snp report REPORT_DATA mismatch")
	}

	ev := &protocol.EnclaveAttestationEvidence{
		Schema:                protocol.EnclaveAttestationSchema,
		CommitmentSHA256:      commitmentHex,
		NonceHex:              hex.EncodeToString(nonceBytes[:]),
		ReportDataHex:         reportDataHex,
		HotelID:               strings.TrimSpace(resp.HotelID),
		SandboxID:             strings.TrimSpace(resp.SandboxID),
		Measurement:           strings.ToLower(strings.TrimSpace(resp.Measurement)),
		ReportB64:             strings.TrimSpace(resp.ReportB64),
		GeneratedAt:           strings.TrimSpace(resp.GeneratedAt),
		BenchVersion:          inputs.BenchVersion,
		AgentID:               strings.TrimSpace(inputs.AgentID),
		ScreenedImageSHA256:   strings.ToLower(strings.TrimSpace(inputs.ScreenedImageSHA256)),
		DatasetSHA256:         strings.ToLower(strings.TrimSpace(inputs.DatasetSHA256)),
		DuelingSliceSHA256:    strings.ToLower(strings.TrimSpace(inputs.DuelingSliceSHA256)),
		Seed:                  strings.TrimSpace(inputs.Seed),
		EgressPolicySHA256:    strings.ToLower(strings.TrimSpace(inputs.EgressPolicySHA256)),
		RelayReceiptSetSHA256: strings.ToLower(strings.TrimSpace(inputs.RelayReceiptSetSHA256)),
		ScoreReportSHA256:     scoreSHA,
	}
	if strings.TrimSpace(resp.GeneratedAt) == "" {
		return protocol.ScoreReport{}, fmt.Errorf("attestation response missing generated_at")
	}
	report.Details.EnclaveAttestation = ev
	return report, nil
}
