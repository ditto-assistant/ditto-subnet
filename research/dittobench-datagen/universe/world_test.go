package universe

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/grade"
)

func TestWorldIdentitiesAreUnambiguous(t *testing.T) {
	for seed := int64(1); seed <= 100; seed++ {
		w := Generate(seed, 3)
		assertUnique(t, seed, "pair id", w.SortedPairIDs())

		var names, nicknames, emails, projectNames, projectAliases, projectRecords, tripAliases []string
		givenCounts := map[string]int{}
		companyHeads := map[string]bool{}
		checkCompany := func(company string) {
			head := strings.ToLower(strings.Fields(company)[0])
			if companyHeads[head] {
				t.Fatalf("seed %d repeats organization head %q", seed, head)
			}
			companyHeads[head] = true
		}
		checkCompany(w.UserCompany)
		for _, p := range w.People {
			names = append(names, p.Name)
			nicknames = append(nicknames, p.Nickname)
			givenCounts[strings.Fields(p.Name)[0]]++
			emails = append(emails, p.Email, p.PreviousEmail)
			if p.Email == p.PreviousEmail {
				t.Fatalf("seed %d person %q has no effective email correction", seed, p.Name)
			}
			if !strings.HasSuffix(p.Email, "@"+companyDomain(p.Employer)) {
				t.Fatalf("seed %d person %q current email %q does not match employer %q", seed, p.Name, p.Email, p.Employer)
			}
			if !strings.HasSuffix(p.PreviousEmail, "@"+companyDomain(p.PreviousEmployer)) {
				t.Fatalf("seed %d person %q previous email %q does not match employer %q", seed, p.Name, p.PreviousEmail, p.PreviousEmployer)
			}
			if p.Employer == p.PreviousEmployer {
				t.Fatalf("seed %d person %q has no employer transition", seed, p.Name)
			}
			checkCompany(p.Employer)
			checkCompany(p.PreviousEmployer)
			if strings.EqualFold(strings.Fields(p.Name)[0], p.Nickname) {
				t.Fatalf("seed %d person %q repeats their given name as nickname", seed, p.Name)
			}
		}
		for _, p := range w.Projects {
			checkCompany(p.Client)
			checkCompany(p.Vendor)
			projectNames = append(projectNames, p.Name)
			projectAliases = append(projectAliases, p.Alias)
			projectRecords = append(projectRecords, p.RecordID)
			if p.OriginalCents == p.CorrectedCents {
				t.Fatalf("seed %d project %q has a no-op invoice correction", seed, p.Alias)
			}
			if p.OutstandingCents != p.CorrectedCents-p.PaidCents {
				t.Fatalf("seed %d project %q has inconsistent ledger math", seed, p.Alias)
			}
			if p.PaidCents%100 != 0 {
				t.Fatalf("seed %d project %q payment %d is not rounded to whole dollars", seed, p.Alias, p.PaidCents)
			}
			if (p.CorrectedCents-p.OriginalCents)%12_500 == 0 {
				t.Fatalf("seed %d project %q retained the artificial $125 correction grid", seed, p.Alias)
			}
			if !projectNamesAreRelated(p.Name, p.Alias) {
				t.Fatalf("seed %d project alias %q is unrelated to formal name %q", seed, p.Alias, p.Name)
			}
		}
		for _, trip := range w.Trips {
			tripAliases = append(tripAliases, trip.Alias)
			if trip.PreviousDays != sum3(trip.OldLegDays) || trip.CurrentDays != sum3(trip.LegDays) {
				t.Fatalf("seed %d trip %q has inconsistent leg totals", seed, trip.Alias)
			}
			if trip.PreviousDays == trip.CurrentDays {
				t.Fatalf("seed %d trip %q has a no-op itinerary correction", seed, trip.Alias)
			}
			for _, forbidden := range []string{"trip", "tour", "museum", "food", "family", "festival", "archive", "research"} {
				if strings.Contains(" "+trip.Alias+" ", " "+forbidden+" ") {
					t.Fatalf("seed %d trip alias %q conflicts with a purpose-shaped word", seed, trip.Alias)
				}
			}
		}
		assertUnique(t, seed, "person name", names)
		assertUnique(t, seed, "person nickname", nicknames)
		assertUnique(t, seed, "email", emails)
		assertUnique(t, seed, "project name", projectNames)
		assertUnique(t, seed, "project alias", projectAliases)
		assertUnique(t, seed, "project record", projectRecords)
		assertUnique(t, seed, "trip alias", tripAliases)
		if seed == 1 {
			hasRepeatedGiven := false
			for _, count := range givenCounts {
				hasRepeatedGiven = hasRepeatedGiven || count > 1
			}
			if !hasRepeatedGiven {
				t.Fatal("full world lacks an intentional repeated common given name")
			}
		}
	}
}

func TestWorldQuestionsHaveThreeNearMissesAndDoNotLeakAnswers(t *testing.T) {
	for _, scale := range []int{1, 2, 3} {
		w := Generate(991+int64(scale), scale)
		for _, c := range w.MemoryCases(24) {
			if len(c.DistractorAnswers) != 3 {
				t.Fatalf("scale %d case %s has %d distractors", scale, c.ID, len(c.DistractorAnswers))
			}
			assertUnique(t, w.Seed, "distractor", c.DistractorAnswers)
			for _, distractor := range c.DistractorAnswers {
				if distractor == c.ExpectedAnswer {
					t.Fatalf("case %s includes its answer as a distractor", c.ID)
				}
			}
			if grade.Hit(c.ExpectedAnswer, c.Question) {
				t.Fatalf("case %s leaks its answer in the question", c.ID)
			}
		}
	}
}

func TestWorldEvidenceDeclarationsMatchOracleDependencies(t *testing.T) {
	w := Generate(123456789, 3)
	plans, err := w.QuestionPlans(150)
	if err != nil {
		t.Fatal(err)
	}
	for _, plan := range plans {
		available := map[string]bool{}
		for _, pairID := range plan.RequiredPairIDs {
			available[pairID] = true
		}
		for _, omitted := range plan.RequiredPairIDs {
			delete(available, omitted)
			if got, ok := w.resolveWithEvidence(plan, available); ok && got == plan.Case.ExpectedAnswer {
				t.Fatalf("case %s still resolves after omitting %s", plan.Case.ID, omitted)
			}
			available[omitted] = true
		}

		broken := plan
		broken.RequiredPairIDs = append([]string(nil), plan.RequiredPairIDs[:len(plan.RequiredPairIDs)-1]...)
		if err := w.validatePlan(broken); err == nil {
			t.Fatalf("case %s accepted incomplete evidence declaration: %v", plan.Case.ID, err)
		}

		switch plan.oracleKind {
		case oracleContactPrevious:
			if available[w.People[plan.oracleIndex].CorrectionPairID] {
				t.Fatalf("previous contact case %s decoratively requires its correction row", plan.Case.ID)
			}
		case oracleProjectLeadPrevious:
			lead := w.People[w.Projects[plan.oracleIndex].Lead]
			if available[lead.CorrectionPairID] {
				t.Fatalf("previous project-lead case %s decoratively requires its correction row", plan.Case.ID)
			}
		case oracleTripChangedLegPrevious:
			trip := w.Trips[plan.oracleIndex]
			if strings.Contains(plan.Case.Question, trip.Countries[changedLeg(trip)]) {
				t.Fatalf("previous trip case %s reveals the corrected leg and bypasses correction evidence", plan.Case.ID)
			}
		}
	}
}

func TestWorldShortcutFilteringKeepsKnownValidSeedsGeneratable(t *testing.T) {
	for _, tc := range []struct {
		seed  int64
		scale int
		count int
	}{{356, 3, 150}, {611, 3, 150}, {682, 2, 45}} {
		plans, err := Generate(tc.seed, tc.scale).QuestionPlans(tc.count)
		if err != nil {
			t.Fatalf("seed %d scale %d: %v", tc.seed, tc.scale, err)
		}
		if len(plans) != tc.count {
			t.Fatalf("seed %d scale %d plans=%d, want %d", tc.seed, tc.scale, len(plans), tc.count)
		}
	}
}

func TestWorldQuestionUnlocksAfterEveryNeedleIsSeeded(t *testing.T) {
	w := Generate(8128, 3)
	plans, err := w.QuestionPlans(150)
	if err != nil {
		t.Fatal(err)
	}
	waves := w.PairWaves(5)
	waveOf := map[string]int{}
	for wave, pairs := range waves {
		for _, pair := range pairs {
			waveOf[pair.PairID] = wave
		}
	}
	for _, plan := range plans {
		unlock := w.UnlockWave(plan, 5)
		for _, id := range plan.RequiredPairIDs {
			if waveOf[id] > unlock {
				t.Fatalf("plan %s unlocks at %d before evidence %s in wave %d", plan.Case.ID, unlock, id, waveOf[id])
			}
		}
	}
}

func assertUnique(t *testing.T, seed int64, label string, values []string) {
	t.Helper()
	seen := map[string]bool{}
	for _, value := range values {
		if seen[value] {
			t.Fatalf("seed %d generated duplicate %s %q", seed, label, value)
		}
		seen[value] = true
	}
}
