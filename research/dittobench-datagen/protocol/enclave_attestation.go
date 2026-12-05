package protocol

// EnclaveAttestationSchema identifies the SN118 Dedicated SEV-SNP enclave
// attestation evidence attached to RunDetails when in-enclave attestation is
// enabled on dittobench-api.
const EnclaveAttestationSchema = "ditto.sn118.enclave_attestation.v1"

// EnclaveCommitmentDomain domain-separates the SHA-256 commitment placed in
// the first 32 bytes of AMD SEV-SNP REPORT_DATA.
const EnclaveCommitmentDomain = "ditto.sn118.enclave_score_commitment.v1"

// EnclaveAttestationEvidence binds a finished ScoreReport to a Dedicated
// Cathedral AMD SEV-SNP hotel attestation report. Additive-optional: nil on
// ordinary validator hosts, preserving existing report bytes.
type EnclaveAttestationEvidence struct {
	Schema                string `json:"schema"`
	CommitmentSHA256      string `json:"commitment_sha256"`
	NonceHex              string `json:"nonce_hex"`
	ReportDataHex         string `json:"report_data_hex"`
	HotelID               string `json:"hotel_id"`
	SandboxID             string `json:"sandbox_id"`
	Measurement           string `json:"measurement"`
	ReportB64             string `json:"report_b64"`
	GeneratedAt           string `json:"generated_at"`
	BenchVersion          int    `json:"bench_version"`
	AgentID               string `json:"agent_id,omitempty"`
	ScreenedImageSHA256   string `json:"screened_image_sha256"`
	DatasetSHA256         string `json:"dataset_sha256"`
	DuelingSliceSHA256    string `json:"dueling_slice_sha256,omitempty"`
	Seed                  string `json:"seed"`
	EgressPolicySHA256    string `json:"egress_policy_sha256"`
	RelayReceiptSetSHA256 string `json:"relay_receipt_set_sha256"`
	ScoreReportSHA256     string `json:"score_report_sha256"`
}
