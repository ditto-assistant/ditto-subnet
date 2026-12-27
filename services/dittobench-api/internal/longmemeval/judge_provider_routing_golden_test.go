package longmemeval

// judgeProviderRoutingGolden is the exact provider block the judge lane sends.
// Platform's confirmation proxy test feeds this same file through its real
// request lock, so this golden is the one place the two processes meet.
//
// Why it exists: #3167 added "zdr" to this block on the strength of a test
// comparing it key for key with research/judge_evaluator.py -- a mirror, not
// the receiver. The proxy compared the block for exact equality with a dict
// that had no "zdr", refused every judge request with a 403, and LongMem
// confirmation failed on every bundle from v0.397.0 until the proxy was fixed
// (ditto-subnet#3214). Pinning the bytes here and asserting on them there is
// the test that would have caught it.
const judgeProviderRoutingGolden = "testdata/judge-provider-routing-v1.json"
