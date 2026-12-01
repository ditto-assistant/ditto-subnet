package scoregates

import "testing"

func TestRunBudgetIsTheFloorCostOfTheCurve(t *testing.T) {
	if _, ok := RunBudgetNanoUSD(BenchVersionV17, 350); ok {
		t.Fatal("v17 has no run budget")
	}
	// 4 cases: 1e9 x 4 / 350 = 11,428,571.4, rounded up so its 350-case
	// normalization reaches the floor threshold (11,428,571 normalizes to
	// 999,999,962).
	for cases, want := range map[int]uint64{350: 1_000_000_000, 175: 500_000_000, 700: 2_000_000_000, 4: 11_428_572} {
		got, ok := RunBudgetNanoUSD(BenchVersionV18, cases)
		if !ok || got != want {
			t.Fatalf("v18 budget for %d cases = %d (%v), want %d", cases, got, ok, want)
		}
	}
	if _, ok := RunBudgetNanoUSD(BenchVersionV18, 0); ok {
		t.Fatal("an empty run has no budget")
	}
	// At exactly the budget the priced factor is on its floor.
	budget, _ := RunBudgetNanoUSD(BenchVersionV18, 350)
	usage := PricedCostUsage{ChatComplete: true, Source: PricedCostSourceRelay, PromptTokens: budget/70 + 1}
	summary := BuildPricedCost(BenchVersionV18, PricedCostEnforce, 350, usage)
	if summary.FactorBPS != pricedCostFloorForVersion(BenchVersionV18) {
		t.Fatalf("factor at the budget %d, want the floor", summary.FactorBPS)
	}
	if MeteredCostNanoUSD(BenchVersionV18, usage) != summary.CostNanoUSD {
		t.Fatal("meter disagrees with the priced-cost block")
	}

	// Bench v19 derives its budget from priced-cost-v3: 2.5 x $0.20 = $0.50 per 350 cases.
	for cases, want := range map[int]uint64{350: 500_000_000, 175: 250_000_000, 700: 1_000_000_000, 4: 5_714_286} {
		got, ok := RunBudgetNanoUSD(BenchVersionV19, cases)
		if !ok || got != want {
			t.Fatalf("v19 budget for %d cases = %d (%v), want %d", cases, got, ok, want)
		}
	}
	v19Budget, _ := RunBudgetNanoUSD(BenchVersionV19, 350)
	v19Usage := PricedCostUsage{ChatComplete: true, Source: PricedCostSourceRelay, PromptTokens: v19Budget/PricedCostV3NanoUSDPerPromptToken + 1}
	v19Summary := BuildPricedCost(BenchVersionV19, PricedCostEnforce, 350, v19Usage)
	if v19Summary.FactorBPS != pricedCostFloorForVersion(BenchVersionV19) {
		t.Fatalf("v19 factor at the budget %d, want the floor %d", v19Summary.FactorBPS, pricedCostFloorForVersion(BenchVersionV19))
	}
	if MeteredCostNanoUSD(BenchVersionV19, v19Usage) != v19Summary.CostNanoUSD {
		t.Fatal("v19 meter disagrees with the priced-cost block")
	}
}
