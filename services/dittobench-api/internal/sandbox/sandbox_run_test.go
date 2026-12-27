package sandbox

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

func writeTestSeccompProfile(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "seccomp.json")
	content := `{"defaultAction":"SCMP_ACT_ERRNO","syscalls":[{"names":["read","write","exit_group"],"action":"SCMP_ACT_ALLOW"}]}`
	if err := os.WriteFile(path, []byte(content), 0o444); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestStartTimeoutDefaultsToTwoMinutes(t *testing.T) {
	if got := (&LocalDocker{}).startTimeout(); got != 2*time.Minute {
		t.Fatalf("zero-value start timeout = %s", got)
	}
}

func TestAvailableRequiresRootlessWhenConfigured(t *testing.T) {
	d := NewLocalDocker()
	d.RequireRootless = true
	d.SeccompProfile = writeTestSeccompProfile(t)
	d.HostGatewayIP = "192.0.2.10"
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		if !reflect.DeepEqual(args, []string{"info", "--format", "{{json .SecurityOptions}}"}) {
			t.Fatalf("unexpected Docker probe: %v", args)
		}
		return []byte(`["name=seccomp,profile=builtin","name=cgroupns"]`), nil
	}
	if err := d.Available(context.Background()); err == nil || !strings.Contains(err.Error(), "not rootless") {
		t.Fatalf("rootful daemon passed required-rootless policy: %v", err)
	}
	d.dockerCommand = func(_ context.Context, _ ...string) ([]byte, error) {
		return []byte(`["name=seccomp,profile=builtin","name=rootless"]`), nil
	}
	if err := d.Available(context.Background()); err != nil {
		t.Fatalf("rootless daemon rejected: %v", err)
	}
}

func TestAvailableRequiresIsolatedDaemonLabelWhenConfigured(t *testing.T) {
	d := NewLocalDocker()
	d.RequireIsolatedDaemon = true
	d.SeccompProfile = writeTestSeccompProfile(t)
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		switch args[len(args)-1] {
		case "{{json .SecurityOptions}}":
			return []byte(`["name=seccomp,profile=builtin","name=cgroupns"]`), nil
		case "{{json .Labels}}":
			return []byte(`["unrelated=value"]`), nil
		default:
			t.Fatalf("unexpected Docker probe: %v", args)
			return nil, nil
		}
	}
	if err := d.Available(context.Background()); err == nil || !strings.Contains(err.Error(), "not the isolated validator daemon") {
		t.Fatalf("unlabelled daemon passed required-isolated policy: %v", err)
	}
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		switch args[len(args)-1] {
		case "{{json .SecurityOptions}}":
			return []byte(`["name=seccomp,profile=builtin","name=cgroupns"]`), nil
		case "{{json .Labels}}":
			return []byte(`["io.heyditto.dittobench.isolated=true"]`), nil
		default:
			t.Fatalf("unexpected Docker probe: %v", args)
			return nil, nil
		}
	}
	if err := d.Available(context.Background()); err != nil {
		t.Fatalf("labelled isolated daemon rejected: %v", err)
	}
}

func TestV8IsolationReadyEnforcesConfiguredRootlessPolicy(t *testing.T) {
	d := NewLocalDocker()
	d.HostGatewayIP = "192.0.2.10"
	d.RequireRootless = true
	d.SeccompProfile = writeTestSeccompProfile(t)
	d.dockerCommand = func(context.Context, ...string) ([]byte, error) {
		return []byte(`["name=seccomp,profile=builtin","name=rootless"]`), nil
	}
	if err := d.V8IsolationReady(context.Background()); err != nil {
		t.Fatalf("verified rootless executor rejected for v8: %v", err)
	}
}

func TestCloneCredentialUsesEphemeralAskpassAndNeverHelperContents(t *testing.T) {
	tokenPath := filepath.Join(t.TempDir(), "github-token")
	const token = "secret-token-never-in-build-context"
	if err := os.WriteFile(tokenPath, []byte(token+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	d := NewLocalDocker()
	d.GitHubTokenFile = tokenPath
	env, cleanup, err := d.cloneEnvironment()
	if err != nil {
		t.Fatal(err)
	}
	askpass := ""
	for _, item := range env {
		if strings.HasPrefix(item, "GIT_ASKPASS=") {
			askpass = strings.TrimPrefix(item, "GIT_ASKPASS=")
		}
	}
	if askpass == "" {
		t.Fatal("missing ephemeral askpass helper")
	}
	helper, err := os.ReadFile(askpass)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(helper), token) {
		t.Fatal("credential was written into askpass helper")
	}
	cleanup()
	if _, err := os.Stat(askpass); !os.IsNotExist(err) {
		t.Fatalf("askpass helper survived cleanup: %v", err)
	}
}

// hasFlagPair reports whether args contains the adjacent pair [flag, value].
func hasFlagPair(args []string, flag, value string) bool {
	for i := 0; i+1 < len(args); i++ {
		if args[i] == flag && args[i+1] == value {
			return true
		}
	}
	return false
}

func TestDiagnosticsCapturesSanitizedResourceEvidence(t *testing.T) {
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		switch args[0] {
		case "inspect":
			return []byte(`{"Running":true,"OOMKilled":false,"ExitCode":0}`), nil
		case "exec":
			return []byte("__memory_events__\nlow 0\nhigh 0\nmax 2\noom 1\noom_kill 1\n__memory_peak__\n3221225472\n__tmpfs__\ntmpfs 524288 524288 0 100% /tmp\n"), nil
		default:
			t.Fatalf("unexpected docker command: %v", args)
			return nil, nil
		}
	}

	d.hostMemAvailable = func() (uint64, bool) { return 8 << 30, true }

	diagnostics := d.Diagnostics(context.Background(), &Handle{ContainerID: "opaque", memoryLimitBytes: 3 << 30})
	if verdict, ok := diagnostics.ResourceFailure(); !ok || verdict.Code != CodeHarnessOOM || !verdict.MinerFault {
		t.Fatalf("expected harness_oom, got %+v %+v", verdict, diagnostics)
	}
	if diagnostics.MemoryPeakBytes == nil || *diagnostics.MemoryPeakBytes != 3221225472 {
		t.Fatalf("memory peak missing: %+v", diagnostics)
	}
	if diagnostics.TmpfsUsedBytes == nil || *diagnostics.TmpfsUsedBytes != 512<<20 {
		t.Fatalf("tmpfs usage missing: %+v", diagnostics)
	}
	if diagnostics.TmpfsCapacityBytes == nil || *diagnostics.TmpfsCapacityBytes != 512<<20 {
		t.Fatalf("tmpfs capacity missing: %+v", diagnostics)
	}
}

func TestDiagnosticsNonOOMExitIsNotInfrastructure(t *testing.T) {
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, _ ...string) ([]byte, error) {
		return []byte(`{"Running":false,"OOMKilled":false,"ExitCode":2}`), nil
	}
	diagnostics := d.Diagnostics(context.Background(), &Handle{ContainerID: "opaque"})
	if _, classified := diagnostics.ResourceFailure(); diagnostics.ExitCode != 2 || classified {
		t.Fatalf("ordinary exit must remain non-infrastructure: %+v", diagnostics)
	}
}

func TestRunArgs_ZeroValuePidsStillBounded(t *testing.T) {
	// A directly-constructed LocalDocker (PidsLimit == 0) must not become
	// --pids-limit 0 (which docker treats as UNLIMITED).
	d := &LocalDocker{HarnessPort: "8080", MemoryLimit: "2g", CPULimit: "2"}
	if !hasFlagPair(d.runArgs("img", nil), "--pids-limit", "512") {
		t.Errorf("zero PidsLimit must default to 512, not 0/unlimited")
	}
}

func TestRunArgs_ExplicitLSMProfiles(t *testing.T) {
	d := NewLocalDocker()
	d.SeccompProfile = "/etc/ditto/seccomp.json"
	d.AppArmorProfile = "ditto-untrusted"
	args := d.runArgs("img", nil)
	if !hasFlagPair(args, "--security-opt", "seccomp=/etc/ditto/seccomp.json") {
		t.Fatalf("seccomp profile missing: %v", args)
	}
	if !hasFlagPair(args, "--security-opt", "apparmor=ditto-untrusted") {
		t.Fatalf("AppArmor profile missing: %v", args)
	}
}

func TestRunArgs_BrokerCapabilityHostUsesGatewayAndBypassesProxy(t *testing.T) {
	d := NewLocalDocker()
	d.RequireRootless = true
	d.HostGatewayIP = "192.0.2.44"
	d.EgressProxy = "http://egress:3128"
	host := "c-" + strings.Repeat("a", 52) + brokerCapabilityHostSuffix
	args := d.runArgs("img", map[string]string{
		"DITTOBENCH_INFERENCE_BASE_URL": "http://" + host + ":11436/v1/inference",
		"OLLAMA_BASE_URL":               "http://" + host + ":11436",
	})
	if !hasFlagPair(args, "--add-host", host+":192.0.2.44") {
		t.Fatalf("broker capability host did not resolve to the trusted gateway: %v", args)
	}
	if !hasFlagPair(args, "-e", "NO_PROXY=host.docker.internal,localhost,127.0.0.1,"+host) {
		t.Fatalf("broker capability host did not bypass the egress proxy: %v", args)
	}
}

func TestBrokerCapabilityHostFromEnvRejectsDrift(t *testing.T) {
	host := "c-" + strings.Repeat("a", 52) + brokerCapabilityHostSuffix
	for name, env := range map[string]map[string]string{
		"mismatched": {
			"DITTOBENCH_INFERENCE_BASE_URL": "http://" + host + ":11436/v1/inference",
			"OLLAMA_BASE_URL":               "http://c-" + strings.Repeat("b", 52) + brokerCapabilityHostSuffix + ":11436",
		},
		"invalid alphabet": {
			"DITTOBENCH_INFERENCE_BASE_URL": "http://c-" + strings.Repeat("0", 52) + brokerCapabilityHostSuffix + ":11436/v1/inference",
			"OLLAMA_BASE_URL":               "http://c-" + strings.Repeat("0", 52) + brokerCapabilityHostSuffix + ":11436",
		},
		"partial": {
			"DITTOBENCH_INFERENCE_BASE_URL": "http://" + host + ":11436/v1/inference",
			"OLLAMA_BASE_URL":               "http://host.docker.internal:11436",
		},
	} {
		t.Run(name, func(t *testing.T) {
			if _, err := brokerCapabilityHostFromEnv(env); err == nil {
				t.Fatal("invalid broker capability host was accepted")
			}
		})
	}
}

func TestRunArgs_OpenRouterShimUsesHostGatewayAndPublicCABundle(t *testing.T) {
	d := NewLocalDocker()
	d.RequireRootless = true
	d.HostGatewayIP = "192.0.2.44"
	d.OpenRouterShimCABundleHostPath = "/var/lib/dittobench-openrouter-shim/ca-bundle.pem"
	d.EgressProxy = "http://egress:3128"
	args := d.runArgs("img:latest", map[string]string{
		"SSL_CERT_FILE":      "/attacker/ca.pem",
		"REQUESTS_CA_BUNDLE": "/attacker/requests.pem",
	})

	if !hasFlagPair(args, "--add-host", "openrouter.ai:192.0.2.44") {
		t.Fatalf("hardcoded OpenRouter did not resolve to the trusted gateway: %v", args)
	}
	wantMount := "type=bind,src=/var/lib/dittobench-openrouter-shim/ca-bundle.pem," +
		"dst=" + OpenRouterShimCABundlePath + ",readonly"
	if !hasFlagPair(args, "--mount", wantMount) {
		t.Fatalf("shim CA bundle was not mounted read-only: %v", args)
	}
	for _, key := range []string{
		"SSL_CERT_FILE",
		"REQUESTS_CA_BUNDLE",
		"CURL_CA_BUNDLE",
		"NODE_EXTRA_CA_CERTS",
	} {
		if !hasFlagPair(args, "-e", key+"="+OpenRouterShimCABundlePath) {
			t.Fatalf("%s did not use the validator CA bundle: %v", key, args)
		}
	}
	if slices.Contains(args, "SSL_CERT_FILE=/attacker/ca.pem") ||
		slices.Contains(args, "REQUESTS_CA_BUNDLE=/attacker/requests.pem") {
		t.Fatalf("caller overrode the shim trust root: %v", args)
	}
	if !hasFlagPair(args, "-e", "NO_PROXY=host.docker.internal,localhost,127.0.0.1,openrouter.ai") {
		t.Fatalf("hardcoded OpenRouter did not bypass the public egress proxy: %v", args)
	}
}

func TestCleanupStaleRemovesOnlyOwnedExplicitResources(t *testing.T) {
	d := NewLocalDocker()
	var calls [][]string
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		calls = append(calls, append([]string(nil), args...))
		switch {
		case reflect.DeepEqual(args, []string{"ps", "-aq", "--filter", "label=io.heyditto.dittobench.run"}):
			return []byte("container-a\ncontainer-b\n"), nil
		case reflect.DeepEqual(args, []string{"rm", "-f", "container-a", "container-b"}):
			return nil, nil
		case reflect.DeepEqual(args, []string{"network", "ls", "-q", "--filter", "label=io.heyditto.dittobench.run"}):
			return []byte("network-a\nnetwork-b\n"), nil
		case reflect.DeepEqual(args, []string{"network", "rm", "network-a"}),
			reflect.DeepEqual(args, []string{"network", "rm", "network-b"}):
			return nil, nil
		default:
			t.Fatalf("unexpected docker command: %v", args)
			return nil, nil
		}
	}

	if err := d.CleanupStale(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(calls) != 5 {
		t.Fatalf("expected five explicit docker calls, got %v", calls)
	}
}

func TestStopRetainingImageAcceptsAlreadyRemovedResourcesCaseInsensitively(t *testing.T) {
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		switch {
		case reflect.DeepEqual(args, []string{"rm", "-f", "container-gone"}):
			return []byte("Error response from daemon: no such container: container-gone\n"), errors.New("exit status 1")
		case reflect.DeepEqual(args, []string{"inspect", "--format", "{{.Id}}", "container-gone"}):
			return []byte("error: no such object: container-gone\n"), errors.New("exit status 1")
		case reflect.DeepEqual(args, []string{"network", "rm", "ditto-job-gone"}):
			return []byte("Error response from daemon: network ditto-job-gone not found\n"), errors.New("exit status 1")
		case reflect.DeepEqual(args, []string{"network", "inspect", "ditto-job-gone"}):
			return []byte("[]\nError response from daemon: network ditto-job-gone not found\n"), errors.New("exit status 1")
		default:
			t.Fatalf("unexpected docker command: %v", args)
			return nil, nil
		}
	}

	err := d.StopRetainingImage(context.Background(), &Handle{
		ContainerID: "container-gone",
		NetworkName: "ditto-job-gone",
	})
	if err != nil {
		t.Fatalf("StopRetainingImage rejected already-removed container/network: %v", err)
	}
}

func TestStopRetainingImageFailsClosedWhenContainerRemovalNotConfirmed(t *testing.T) {
	d := NewLocalDocker()
	var calls [][]string
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		calls = append(calls, append([]string(nil), args...))
		switch {
		case reflect.DeepEqual(args, []string{"rm", "-f", "container-stuck"}):
			return nil, nil
		case reflect.DeepEqual(args, []string{"inspect", "--format", "{{.Id}}", "container-stuck"}):
			return []byte("Cannot connect to the Docker daemon\n"), errors.New("exit status 1")
		default:
			t.Fatalf("unexpected docker command after failed container verification: %v", args)
			return nil, nil
		}
	}

	err := d.StopRetainingImage(context.Background(), &Handle{
		ContainerID: "container-stuck",
		NetworkName: "ditto-job-stuck",
	})
	if err == nil {
		t.Fatal("expected error when container removal could not be verified")
	}
	if len(calls) != 2 {
		t.Fatalf("expected stop after failed container verification, got %v", calls)
	}
}

// --- container log capture (benchmark failure evidence) ---------------------

func TestLogsReturnsBoundedTailOfContainerOutput(t *testing.T) {
	d := NewLocalDocker()
	var got []string
	d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
		got = args
		return []byte(strings.Repeat("a", 10_000) + "BOOT FAILED"), nil
	}

	out := d.Logs(context.Background(), &Handle{ContainerID: "c1"})
	if !strings.HasSuffix(out, "BOOT FAILED") {
		t.Fatalf("tail did not keep the most recent output: %q", out[max(0, len(out)-40):])
	}
	// "…" + ContainerLogTailBytes bytes; the marker is multi-byte, so bound on
	// the payload rather than on the whole string.
	if len(out) > ContainerLogTailBytes+len("…") {
		t.Fatalf("log tail is unbounded: %d bytes", len(out))
	}
	if got[0] != "logs" || !hasFlagPair(got, "--tail", containerLogLines) {
		t.Fatalf("logs were not pre-bounded at the daemon: %v", got)
	}
}

func TestLogsReturnsEmptyWhenTheContainerProducedNothing(t *testing.T) {
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, _ ...string) ([]byte, error) {
		return []byte("   \n\n "), nil
	}
	if out := d.Logs(context.Background(), &Handle{ContainerID: "c1"}); out != "" {
		t.Fatalf("whitespace-only output must read as no evidence, got %q", out)
	}
}

func TestLogsReturnsEmptyWhenTheRuntimeCannotBeQueried(t *testing.T) {
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, _ ...string) ([]byte, error) {
		return nil, errors.New("no such container")
	}
	if out := d.Logs(context.Background(), &Handle{ContainerID: "gone"}); out != "" {
		t.Fatalf("unqueryable runtime must yield no evidence, got %q", out)
	}
	if out := d.Logs(context.Background(), nil); out != "" {
		t.Fatalf("nil handle must yield no evidence, got %q", out)
	}
}

func TestLogsRedactBrokerCapabilityInsideHostname(t *testing.T) {
	const capability = "abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrst"
	if len(capability) != 52 {
		t.Fatal("test capability must retain the production wire length")
	}
	host := "c-" + capability + brokerCapabilityHostSuffix
	d := NewLocalDocker()
	d.dockerCommand = func(_ context.Context, _ ...string) ([]byte, error) {
		return []byte("OPENAI_API_KEY=" + capability + " gateway=http://" + host + ":11436/v1/inference"), nil
	}
	handle := &Handle{
		ContainerID: "c1",
		injectedSecrets: credentialEnvValues(map[string]string{
			"OPENAI_API_KEY": capability,
		}),
	}

	out := d.Logs(context.Background(), handle)
	if strings.Contains(out, capability) || strings.Contains(out, host) {
		t.Fatalf("broker capability survived redaction: %q", out)
	}
	if !strings.Contains(out, "<redacted>") {
		t.Fatalf("broker capability was removed without a redaction marker: %q", out)
	}
}

// The v7 lock injects the fixed non-secret placeholder "ticket" under three
// credential-shaped keys. Masking it would replace a common word throughout
// every harness log for no security benefit.
func TestCredentialEnvValuesIgnoresShortPlaceholdersAndNonCredentialKeys(t *testing.T) {
	got := credentialEnvValues(map[string]string{
		"CHUTES_API_KEY":      "ticket",
		"OPENAI_API_KEY":      "ticket",
		"CHUTES_BASE_URL":     "http://host.docker.internal:11436/v1/inference",
		"DITTOBENCH_MODEL":    "some/long-model-identifier",
		"DITTOBENCH_DB":       "/tmp/dittobench.db",
		"REAL_SECRET_TOKEN":   "0123456789abcdef",
		"ANOTHER_PASSWORD_XX": "0123456789abcdef-longer",
	})
	want := []string{"0123456789abcdef-longer", "0123456789abcdef"}
	if !slices.Equal(got, want) {
		t.Fatalf("credential values = %v, want %v (longest first)", got, want)
	}
}

func TestShippedSeccompProfileIsRestrictiveAndPortable(t *testing.T) {
	profilePath := filepath.Join("seccomp_miner.json")
	if err := validateSeccompProfileFile(profilePath); err != nil {
		t.Fatalf("shipped seccomp profile failed validation: %v", err)
	}
	raw, err := os.ReadFile(profilePath)
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		DefaultAction string `json:"defaultAction"`
		ArchMap       []struct {
			Architecture string `json:"architecture"`
		} `json:"archMap"`
		Syscalls []struct {
			Names    []string `json:"names"`
			Action   string   `json:"action"`
			ErrnoRet *int     `json:"errnoRet"`
			Args     []struct {
				Index uint   `json:"index"`
				Value uint64 `json:"value"`
				Op    string `json:"op"`
			} `json:"args"`
		} `json:"syscalls"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.DefaultAction != "SCMP_ACT_ERRNO" {
		t.Fatalf("defaultAction = %q, want SCMP_ACT_ERRNO", doc.DefaultAction)
	}
	arches := make(map[string]bool)
	for _, entry := range doc.ArchMap {
		arches[entry.Architecture] = true
	}
	for _, wantArch := range []string{"SCMP_ARCH_X86_64", "SCMP_ARCH_AARCH64"} {
		if !arches[wantArch] {
			t.Fatalf("missing architecture %q in seccomp_miner.json", wantArch)
		}
	}
	forbidden := map[string]bool{
		"io_uring_setup": true, "io_uring_enter": true, "io_uring_register": true,
		"ptrace": true, "process_vm_readv": true, "process_vm_writev": true,
		"userfaultfd": true, "bpf": true, "perf_event_open": true,
		"keyctl": true, "add_key": true, "request_key": true,
		"unshare": true, "setns": true, "mount": true, "umount2": true,
		"pivot_root": true, "chroot": true, "kexec_load": true, "kexec_file_load": true,
		"init_module": true, "finit_module": true, "delete_module": true,
		"reboot": true, "swapon": true, "swapoff": true, "syslog": true,
		"personality": true, "open_by_handle_at": true, "seccomp": true,
	}
	sawCloneFilter := false
	sawClone3Enosys := false
	for _, rule := range doc.Syscalls {
		if rule.Action == "SCMP_ACT_ALLOW" {
			for _, name := range rule.Names {
				if forbidden[name] {
					t.Fatalf("high-risk syscall %q must not be allowed in seccomp_miner.json", name)
				}
				if name == "clone" {
					if len(rule.Args) == 0 || rule.Args[0].Op != "SCMP_CMP_MASKED_EQ" || rule.Args[0].Value != 2114060288 {
						t.Fatalf("clone rule must mask namespace creation flags: %+v", rule)
					}
					sawCloneFilter = true
				}
			}
		}
		if rule.Action == "SCMP_ACT_ERRNO" && slices.Contains(rule.Names, "clone3") {
			if rule.ErrnoRet == nil || *rule.ErrnoRet != 38 {
				t.Fatalf("clone3 must return ENOSYS (38), got %+v", rule)
			}
			sawClone3Enosys = true
		}
	}
	if !sawCloneFilter || !sawClone3Enosys {
		t.Fatalf("missing required clone/clone3 portability rules: clone=%t clone3=%t", sawCloneFilter, sawClone3Enosys)
	}
}

func TestSecurityPolicyFailsClosedOnMissingUnconfinedOrInvalidSeccomp(t *testing.T) {
	dir := t.TempDir()
	allowDefault := filepath.Join(dir, "allow.json")
	if err := os.WriteFile(allowDefault, []byte(`{"defaultAction":"SCMP_ACT_ALLOW","syscalls":[{"names":["read"],"action":"SCMP_ACT_ALLOW"}]}`), 0o444); err != nil {
		t.Fatal(err)
	}
	emptySyscalls := filepath.Join(dir, "empty.json")
	if err := os.WriteFile(emptySyscalls, []byte(`{"defaultAction":"SCMP_ACT_ERRNO","syscalls":[]}`), 0o444); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name            string
		isolated        bool
		rootless        bool
		seccompProfile  string
		appArmorProfile string
		wantErr         string
	}{
		{"empty seccomp on isolated daemon", true, false, "", "", "seccomp profile is required"},
		{"empty seccomp on rootless daemon", false, true, "", "", "seccomp profile is required"},
		{"unconfined seccomp", true, false, "Unconfined", "", "unconfined"},
		{"missing seccomp file", true, false, filepath.Join(dir, "missing.json"), "", "unavailable"},
		{"directory as seccomp file", true, false, dir, "", "regular file"},
		{"permissive defaultAction", true, false, allowDefault, "", "restrictive defaultAction"},
		{"empty syscalls list", true, false, emptySyscalls, "", "explicit syscall rules"},
		{"unconfined apparmor", false, false, "", "UNCONFINED", "unconfined"},
		{"invalid apparmor name", false, false, "", "bad,profile", "invalid"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			d := NewLocalDocker()
			d.RequireIsolatedDaemon = tc.isolated
			d.RequireRootless = tc.rootless
			d.HostGatewayIP = "192.0.2.10"
			d.SeccompProfile = tc.seccompProfile
			d.AppArmorProfile = tc.appArmorProfile
			d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
				if len(args) > 0 && args[0] == "info" {
					return []byte(`["name=seccomp,profile=builtin","name=rootless","name=apparmor"]`), nil
				}
				t.Fatalf("unexpected docker command on rejected policy: %v", args)
				return nil, nil
			}
			if err := d.Available(context.Background()); err == nil || !strings.Contains(err.Error(), tc.wantErr) {
				t.Fatalf("Available() err = %v, want substring %q", err, tc.wantErr)
			}
			if _, err := d.Run(context.Background(), "img:latest", nil); err == nil || !strings.Contains(err.Error(), tc.wantErr) {
				t.Fatalf("Run() err = %v, want substring %q", err, tc.wantErr)
			}
		})
	}
}

func TestAppArmorAutoAndExplicitPolicyResolution(t *testing.T) {
	seccompPath := writeTestSeccompProfile(t)
	t.Run("auto applies docker-default when supported", func(t *testing.T) {
		d := NewLocalDocker()
		d.SeccompProfile = seccompPath
		d.AppArmorProfile = AppArmorProfileAuto
		var runArgs []string
		d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
			switch args[0] {
			case "info":
				return []byte(`["name=apparmor","name=seccomp,profile=builtin"]`), nil
			case "run":
				runArgs = append([]string(nil), args...)
				return nil, errors.New("stop after capture")
			case "rm":
				return nil, nil
			default:
				t.Fatalf("unexpected docker command: %v", args)
				return nil, nil
			}
		}
		if _, err := d.Run(context.Background(), "img:latest", nil); err == nil {
			t.Fatal("expected capture error")
		}
		if !hasFlagPair(runArgs, "--security-opt", "seccomp="+seccompPath) {
			t.Fatalf("missing seccomp flag: %v", runArgs)
		}
		if !hasFlagPair(runArgs, "--security-opt", "apparmor=docker-default") {
			t.Fatalf("expected apparmor=docker-default: %v", runArgs)
		}
		if hasFlagPair(runArgs, "--security-opt", "apparmor=auto") {
			t.Fatalf("literal apparmor=auto must never be passed: %v", runArgs)
		}
	})

	t.Run("auto falls back cleanly when daemon lacks AppArmor", func(t *testing.T) {
		d := NewLocalDocker()
		d.SeccompProfile = seccompPath
		d.AppArmorProfile = AppArmorProfileAuto
		var runArgs []string
		d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
			switch args[0] {
			case "info":
				return []byte(`["name=seccomp,profile=builtin","name=cgroupns"]`), nil
			case "run":
				runArgs = append([]string(nil), args...)
				return nil, errors.New("stop after capture")
			case "rm":
				return nil, nil
			default:
				t.Fatalf("unexpected docker command: %v", args)
				return nil, nil
			}
		}
		if err := d.Available(context.Background()); err != nil {
			t.Fatalf("auto AppArmor fallback must succeed in Available(): %v", err)
		}
		if _, err := d.Run(context.Background(), "img:latest", nil); err == nil {
			t.Fatal("expected capture error")
		}
		for _, arg := range runArgs {
			if strings.HasPrefix(arg, "apparmor=") {
				t.Fatalf("unexpected apparmor flag when unsupported: %v", runArgs)
			}
		}
	})

	t.Run("explicit profile fails closed when daemon lacks AppArmor", func(t *testing.T) {
		d := NewLocalDocker()
		d.SeccompProfile = seccompPath
		d.AppArmorProfile = "ditto-untrusted"
		d.dockerCommand = func(_ context.Context, args ...string) ([]byte, error) {
			if args[0] == "info" {
				return []byte(`["name=seccomp,profile=builtin","name=cgroupns"]`), nil
			}
			t.Fatalf("run must not execute when explicit AppArmor is unsupported: %v", args)
			return nil, nil
		}
		if err := d.Available(context.Background()); err == nil || !strings.Contains(err.Error(), "AppArmor support") {
			t.Fatalf("Available() accepted unsupported explicit AppArmor: %v", err)
		}
		if _, err := d.Run(context.Background(), "img:latest", nil); err == nil || !strings.Contains(err.Error(), "AppArmor support") {
			t.Fatalf("Run() accepted unsupported explicit AppArmor: %v", err)
		}
	})
}
