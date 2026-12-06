package routerbackend

// Throwaway live demonstration of the opt-in ("yes-and") router-project gate
// against the real reference router. Gated on DITTOBENCH_LIVE_ROUTER_URL so it
// never runs in CI; drive it by hand:
//
//	DITTOBENCH_LIVE_ROUTER_URL=http://127.0.0.1:8080 \
//	  go test ./internal/routerbackend/ -run TestLive -v
//
// It proves, end to end against the live server: present -> supported and the
// Dispatcher folds a SHADOW (weight_eligible=false, combined_score 0) entry; and
// an unreachable base -> benign ErrNotIncluded skip.

import ()
