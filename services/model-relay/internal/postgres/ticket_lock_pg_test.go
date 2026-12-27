package postgres_test

import (
	"context"
	"errors"
	"testing"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	dbpg "github.com/ditto-assistant/model-relay/internal/postgres"
)

// Relay transactions on one ticket must not queue behind each other, but a
// Platform writer (a revocation, a re-lease) must still wait for all of them.
func TestTicketShareLockAdmitsRelaysAndExcludesWriters(t *testing.T) {
	f := newFixture(t)
	ctx := t.Context()

	begin := func() pgx.Tx {
		t.Helper()
		tx, err := f.pool.Begin(ctx)
		if err != nil {
			t.Fatalf("begin: %v", err)
		}
		t.Cleanup(func() { _ = tx.Rollback(context.Background()) })
		if _, err := tx.Exec(ctx, "SET LOCAL lock_timeout = '250ms'"); err != nil {
			t.Fatalf("lock_timeout: %v", err)
		}
		return tx
	}
	share := func(tx pgx.Tx) {
		t.Helper()
		if _, err := f.queries.WithTx(tx).GetValidatorTicketForShare(ctx, dbpg.GetValidatorTicketForShareParams{
			AgentID:         pgUUID(f.agentID),
			BenchVersion:    testBenchVersion,
			ValidatorHotkey: testHotkey,
		}); err != nil {
			t.Fatalf("share lock: %v", err)
		}
	}
	write := func(tx pgx.Tx) error {
		_, err := tx.Exec(ctx,
			`UPDATE validator_tickets SET deadline = now()
			  WHERE agent_id = $1 AND bench_version = $2 AND validator_hotkey = $3`,
			pgUUID(f.agentID), testBenchVersion, testHotkey)
		return err
	}

	first, second := begin(), begin()
	share(first)
	share(second) // times out if the first relay transaction excludes it

	var pgErr *pgconn.PgError
	if err := write(begin()); !errors.As(err, &pgErr) || pgErr.Code != "55P03" {
		t.Fatalf("a ticket write must wait for in-flight relays, got %v", err)
	}
	if err := first.Commit(ctx); err != nil {
		t.Fatalf("commit first: %v", err)
	}
	if err := write(begin()); !errors.As(err, &pgErr) || pgErr.Code != "55P03" {
		t.Fatalf("a ticket write must wait for the last relay too, got %v", err)
	}
	if err := second.Commit(ctx); err != nil {
		t.Fatalf("commit second: %v", err)
	}
	if err := write(begin()); err != nil {
		t.Fatalf("a ticket write must proceed once relays commit: %v", err)
	}
}
