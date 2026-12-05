package main

import (
	"context"
	"fmt"
	"log"
	"os"
	"strconv"
	"strings"

	"github.com/ditto-assistant/dittobench-api/internal/enclaveattest"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// attachEnclaveAttestation is opt-in (off unless DITTOBENCH_ENCLAVE_ATTEST_ENABLED=1).
// When enabled inside a Dedicated Cathedral AMD SEV-SNP hotel, it binds the
// finished ScoreReport, screened image digest, dataset/dueling-slice digests,
// egress policy hash, and relay receipt set into a chip-signed REPORT_DATA
// attestation before finishing the run.
func (s *server) attachEnclaveAttestation(
	ctx context.Context,
	report protocol.ScoreReport,
	req submitRequest,
	sliceSHA string,
	relayExecution relayExecutionSummary,
) (protocol.ScoreReport, error) {
	if !strings.EqualFold(strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_ATTEST_ENABLED")), "1") &&
		!strings.EqualFold(strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_ATTEST_ENABLED")), "true") {
		return report, nil
	}
	attestURL := strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_ATTEST_URL"))
	sandboxID := strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_SANDBOX_ID"))
	hotelID := strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_HOTEL_ID"))
	apiKeyFile := strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_API_KEY_FILE"))
	egressPolicySHA := strings.ToLower(strings.TrimSpace(os.Getenv("DITTOBENCH_ENCLAVE_EGRESS_POLICY_SHA256")))
	if attestURL == "" || sandboxID == "" || egressPolicySHA == "" {
		return protocol.ScoreReport{}, fmt.Errorf(
			"enclave attestation enabled but DITTOBENCH_ENCLAVE_ATTEST_URL, " +
				"DITTOBENCH_ENCLAVE_SANDBOX_ID, and DITTOBENCH_ENCLAVE_EGRESS_POLICY_SHA256 are required",
		)
	}
	imageSHA := strings.ToLower(strings.TrimSpace(req.ScreenedImageSHA256))
	if imageSHA == "" {
		imageSHA = strings.ToLower(strings.TrimSpace(req.TarballSHA256))
	}
	sliceSHA = strings.ToLower(strings.TrimSpace(sliceSHA))
	datasetSHA := ""
	if report.Details != nil {
		datasetSHA = strings.ToLower(strings.TrimSpace(report.Details.DatasetSHA256))
	}
	relaySummaryToken := fmt.Sprintf(
		"requests=%d:successes=%d:infra_failures=%d:upstream_attempts=%d",
		relayExecution.Requests,
		relayExecution.Successes,
		relayExecution.InfrastructureFailures,
		relayExecution.UpstreamAttempts,
	)
	relayReceiptSetSHA := enclaveattest.ComputeRelayReceiptSetSHA256([]string{relaySummaryToken})

	attestor := &enclaveattest.CathedralHTTPAttestor{
		BaseURL:    attestURL,
		SandboxID:  sandboxID,
		HotelID:    hotelID,
		APIKeyFile: apiKeyFile,
	}
	attached, err := enclaveattest.AttachEvidence(ctx, attestor, report, enclaveattest.CommitmentInputs{
		BenchVersion:          req.BenchVersion,
		AgentID:               strings.TrimSpace(req.InferenceAgentID),
		ScreenedImageSHA256:   imageSHA,
		DatasetSHA256:         datasetSHA,
		DuelingSliceSHA256:    sliceSHA,
		Seed:                  strconv.FormatInt(report.Seed, 10),
		EgressPolicySHA256:    egressPolicySHA,
		RelayReceiptSetSHA256: relayReceiptSetSHA,
	}, nil)
	if err != nil {
		return protocol.ScoreReport{}, err
	}
	if attached.Details != nil && attached.Details.EnclaveAttestation != nil {
		log.Printf(
			"run %s: enclave attestation attached hotel=%s sandbox=%s commitment=%s",
			report.RunID,
			attached.Details.EnclaveAttestation.HotelID,
			attached.Details.EnclaveAttestation.SandboxID,
			attached.Details.EnclaveAttestation.CommitmentSHA256,
		)
	}
	return attached, nil
}
