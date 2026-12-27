"""Add explicit security_popi bucket to popi_settings and seed baseline capabilities.

Revision ID: d50b2e8f7a41
Revises: c49a1d7e6f30
Create Date: 2026-12-22

1. Gives ``mac_runner_security`` its own explicit emission bucket
   (``security_popi_share_bps`` default 800 bps / 8%,
   ``security_target_active_credits`` default 4.0) so tracks and buckets are
   1-to-1:
   - ``agent_popi`` (``track == 'agent'``): 6400 bps (64%), target 10.0 credits
   - ``generator_pobi`` (``track == 'generator'``): 1600 bps (16%), target 4.0 credits
   - ``security_popi`` (``track == 'mac_runner_security'``): 800 bps (8%),
     target 4.0 credits
   - ``gate_slice`` (Stage-1 researchability floor): 1200 bps (12%),
     target 5 submissions
   If the existing singleton row (``id = 1``) still holds the untouched old
   defaults (7200/1600/1200), updates it to 6400/1600/800/1200 without touching
   ``mode``. Any customized 3-bucket split summing to 10000 keeps its shares
   with ``security_popi_share_bps = 0`` so the 4-bucket sum constraint holds.

2. Idempotently seeds the initial 16-entry Public Shipped-Capabilities Catalog
   across all three tracks (14 ``agent``, 1 ``generator``, 1
   ``mac_runner_security``) using ``ON CONFLICT (slug) DO NOTHING`` so ``/popi``
   and the Multi-Model Council start with the live baseline catalog on deploy.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d50b2e8f7a41"
down_revision: str | Sequence[str] | None = "c49a1d7e6f30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BUCKET_SUM_CK_BARE = "popi_settings_bucket_sum_check"
_BUCKET_SUM_CK_RENDERED = "ck_popi_settings_popi_settings_bucket_sum_check"
_SEED_CREATED_BY = "seed:popi-baseline"

_BASELINE_CAPABILITIES: tuple[dict[str, str], ...] = (
    {
        "slug": "hybrid-memory-retrieval",
        "title": "Hybrid Semantic and Lexical Memory Retrieval",
        "summary": (
            "Combines dense vector search with lexical matching, learned ranking "
            "weights, and subject-scoped recall for long-horizon conversational memory."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/composite-mlp-v2-how-ditto-ranks-memories-now"
        ),
        "track": "agent",
    },
    {
        "slug": "personal-knowledge-graph-dreaming",
        "title": "Personal Knowledge Graph & Dreaming Pipeline",
        "summary": (
            "Background consolidation that extracts entities, links related memories "
            "across conversations, and builds a structured user knowledge graph."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/dreaming-pipeline-how-ditto-builds-your-knowledge-graph"
        ),
        "track": "agent",
    },
    {
        "slug": "multihop-memory-and-two-stage-tool-routing",
        "title": "Multi-Hop Entity Bridge Recall & Two-Stage Tool Routing",
        "summary": (
            "Resolves two-clue entity bridges, personalized PageRank focus graphs, "
            "bidirectional date back-links, chronological supersession trails, and "
            "lazy two-stage tool catalog routing with dependency closure."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/multihop-memory-and-two-stage-tool-routing"
        ),
        "track": "agent",
    },
    {
        "slug": "read-only-indirect-prompt-injection-guard",
        "title": "Read-Only Indirect Prompt-Injection Side-Effect Guard",
        "summary": (
            "Deterministic execution-boundary protection ensuring pure read-only "
            "user questions cannot trigger external write or send side effects."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/read-only-questions-cannot-send-email"
        ),
        "track": "agent",
    },
    {
        "slug": "name-disambiguation-temporal-anchors-boilerplate-compaction",
        "title": (
            "Ambiguous Name Disambiguation, Relative Timelines & Boilerplate Compaction"
        ),
        "summary": (
            "Surfaces disambiguation hints for colliding first names, retrieves split "
            "relative-event temporal anchors, and compacts repeated boilerplate text."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/which-alex-three-recall-clarity-fixes"
        ),
        "track": "agent",
    },
    {
        "slug": "per-turn-tool-control-typo-voice-recall-and-corrections",
        "title": "Per-Turn Tool Revocation, Typo/Voice Recall & Exact Corrections",
        "summary": (
            "Enforces per-turn user tool revocations, follows unread-link loose ends, "
            "tolerates QWERTY/edit typos and spoken codes, traverses nested "
            "possessives, verifies list completeness, and replays as-of state."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/boundaries-everyday-recall-and-cleaner-corrections"
        ),
        "track": "agent",
    },
    {
        "slug": "acronym-bridging-numeral-normalization-and-whole-set-sweep",
        "title": (
            "Acronym Bridging, Ordinal/Numeral Normalization & Whole-Set Entity Sweep"
        ),
        "summary": (
            "Connects initials/acronyms to full phrases, normalizes ordinal and "
            "numeral words, and runs bounded whole-set entity sweeps with alias "
            "union-find for multi-constraint questions."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/acronyms-spoken-numbers-and-whole-set-memory-sweep"
        ),
        "track": "agent",
    },
    {
        "slug": "iso-iata-gazetteer-option-list-recall-and-readonly-hints",
        "title": (
            "ISO/IATA Code Gazetteer, Elimination-Choice Recall "
            "& Read-Only Lookup Hints"
        ),
        "summary": (
            "Bridges standard ISO currency/country and IATA airport codes, recalls "
            "assistant option lists resolved by elimination, and restricts "
            "empty-result sibling hints to read-only lookups."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/shorthand-remaining-options-and-smarter-lookups"
        ),
        "track": "agent",
    },
    {
        "slug": "spoken-serials-relative-day-and-ruled-out-verification",
        "title": (
            "Spoken Serials/Roman Numerals, Relative-Day Bridging "
            "& Post-Change Verification"
        ),
        "summary": (
            "Normalizes spoken two-by-two serials and Roman numerals, resolves "
            "relative-day calendar mentions, retains ruled-out candidate evidence, "
            "and verifies dense entities after changes."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/spoken-codes-yesterday-notes-and-staying-current"
        ),
        "track": "agent",
    },
    {
        "slug": "session-episode-continuation-parallel-guard-and-excerpt-compaction",
        "title": (
            "Session-Episode Continuation, Parallel-Row Guard & Excerpt Compaction"
        ),
        "summary": (
            "Links dated session continuations and retractions, filters "
            "parallel-template sibling decoys with co-membership exemptions, and "
            "compacts noisy note excerpts."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/following-up-focused-rows-and-cleaner-excerpts"
        ),
        "track": "agent",
    },
    {
        "slug": "structured-table-recall-discourse-linking-and-source-envelopes",
        "title": (
            "Two-Step Structured Table Recall, Cross-Turn Discourse Linking "
            "& Source Envelopes"
        ),
        "summary": (
            "Discovers unquoted/template-clustered structured lists for two-step "
            "extraction and computation, links cross-turn anaphoric follow-ups, and "
            "preserves bounded source envelopes with competing surname alternatives."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/structured-lists-follow-ups-and-clean-context"
        ),
        "track": "agent",
    },
    {
        "slug": "category-recall-alternate-forms-and-date-anchored-follow-ups",
        "title": (
            "Category-Aware Recall, Canonical Alternate Forms "
            "& Date-Anchored Follow-Ups"
        ),
        "summary": (
            "Labels entities with everyday taxonomic categories at ingestion, indexes "
            "canonical alternate forms for general-knowledge shorthand, and anchors "
            "relative follow-up time references to the originating session date."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/category-recall-alternate-forms-and-date-anchored-follow-ups"
        ),
        "track": "agent",
    },
    {
        "slug": "codemode-automations-and-recipes",
        "title": "Code Mode Tool Execution, Automations & Recipes",
        "summary": (
            "Executes multi-step tool workflows and reusable scheduled automations in "
            "a sandboxed Code Mode runtime with user approval gates."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/put-your-ai-on-autopilot-automations-recipes-and-code-mode"
        ),
        "track": "agent",
    },
    {
        "slug": "recurring-schedules-returns-and-exact-math",
        "title": (
            "Recurring Schedules, Borrowed-Item Returns, Cross-Month Dates & Exact Math"
        ),
        "summary": (
            "Expands recurring weekly and multi-week schedules to link later "
            "date-only closures, pairs custody sign-out and lending notes with later "
            "returns while ignoring travel check-ins, back-calculates cross-month "
            "relative date phrases, and verifies standalone same-currency equations "
            "with exact decimal arithmetic."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/recurring-schedules-borrowed-items-cross-month-dates-and-exact-math"
        ),
        "track": "agent",
    },
    {
        "slug": "dittobench-v20-self-rebuilding-generator",
        "title": (
            "DittoBench v20 Self-Rebuilding Generator & Multi-Call Evaluation Suite"
        ),
        "summary": (
            "Adversarial self-rebuilding synthetic task generator competition "
            "evaluating long-horizon memory recall, scaled tool catalogs, and "
            "multi-step tool encounters."
        ),
        "blog_post_url": (
            "https://heyditto.ai/blog/dittobench-v2-the-benchmark-that-rebuilds-itself"
        ),
        "track": "generator",
    },
    {
        "slug": "mac-runner-tier2-vz-isolation",
        "title": "Apple Virtualization.framework Tier 2 Isolation & Network Hardening",
        "summary": (
            "Runs isolated macOS guest VMs via Apple Virtualization.framework with "
            "pf egress filtering, enforced 2-VM host capacity caps, and authenticated "
            "sidecar control boundaries."
        ),
        "blog_post_url": "https://github.com/ditto-assistant/mac-runner",
        "track": "mac_runner_security",
    },
)


def upgrade() -> None:
    # 1. Drop legacy 3-bucket sum check constraint before adding security_popi.
    op.execute(
        f"ALTER TABLE popi_settings DROP CONSTRAINT IF EXISTS {_BUCKET_SUM_CK_BARE}"
    )
    op.execute(
        f"ALTER TABLE popi_settings DROP CONSTRAINT IF EXISTS {_BUCKET_SUM_CK_RENDERED}"
    )

    # 2. Add explicit security_popi bucket columns and align agent default to 6400 bps.
    op.add_column(
        "popi_settings",
        sa.Column(
            "security_popi_share_bps",
            sa.Integer(),
            nullable=False,
            server_default="800",
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "security_target_active_credits",
            sa.Float(),
            nullable=False,
            server_default="4.0",
        ),
    )
    op.alter_column(
        "popi_settings",
        "agent_popi_share_bps",
        existing_type=sa.Integer(),
        server_default="6400",
    )

    # 3. Migrate untouched default singleton row (7200/1600/1200 -> 6400/1600/800/1200)
    #    without modifying mode. Preserve any custom 3-bucket splits by zeroing the
    #    new security bucket so the 4-bucket sum constraint always holds.
    op.execute(
        """
        UPDATE popi_settings
        SET agent_popi_share_bps = 6400,
            security_popi_share_bps = 800
        WHERE id = 1
          AND agent_popi_share_bps = 7200
          AND generator_pobi_share_bps = 1600
          AND gate_slice_share_bps = 1200
        """
    )
    op.execute(
        """
        UPDATE popi_settings
        SET security_popi_share_bps = 0
        WHERE id = 1
          AND (
              agent_popi_share_bps
              + generator_pobi_share_bps
              + security_popi_share_bps
              + gate_slice_share_bps
          ) <> 10000
          AND (
              agent_popi_share_bps
              + generator_pobi_share_bps
              + gate_slice_share_bps
          ) = 10000
        """
    )

    # 4. Enforce bounds and 4-bucket sum == 10000.
    op.create_check_constraint(
        "popi_settings_security_bps_check",
        "popi_settings",
        "security_popi_share_bps BETWEEN 0 AND 10000",
    )
    op.create_check_constraint(
        "popi_settings_security_target_check",
        "popi_settings",
        "security_target_active_credits > 0 "
        "AND security_target_active_credits <= 100000",
    )
    op.create_check_constraint(
        _BUCKET_SUM_CK_BARE,
        "popi_settings",
        "agent_popi_share_bps + generator_pobi_share_bps "
        "+ security_popi_share_bps + gate_slice_share_bps = 10000",
    )

    # 5. Idempotently seed the Public Shipped-Capabilities Catalog baseline.
    conn = op.get_bind()
    insert_stmt = sa.text(
        """
        INSERT INTO popi_capabilities (
            slug, title, summary, blog_post_url, track, shipped_at, created_by
        )
        VALUES (
            :slug, :title, :summary, :blog_post_url, :track, NOW(), :created_by
        )
        ON CONFLICT (slug) DO NOTHING
        """
    )
    for entry in _BASELINE_CAPABILITIES:
        conn.execute(
            insert_stmt,
            {**entry, "created_by": _SEED_CREATED_BY},
        )


def downgrade() -> None:
    op.execute(
        f"ALTER TABLE popi_settings DROP CONSTRAINT IF EXISTS {_BUCKET_SUM_CK_BARE}"
    )
    op.execute(
        f"ALTER TABLE popi_settings DROP CONSTRAINT IF EXISTS {_BUCKET_SUM_CK_RENDERED}"
    )
    op.drop_constraint(
        "popi_settings_security_target_check", "popi_settings", type_="check"
    )
    op.drop_constraint(
        "popi_settings_security_bps_check", "popi_settings", type_="check"
    )
    # Fold security_popi_share_bps back into agent_popi_share_bps before dropping.
    op.execute(
        """
        UPDATE popi_settings
        SET agent_popi_share_bps = agent_popi_share_bps + security_popi_share_bps
        WHERE id = 1
        """
    )
    op.alter_column(
        "popi_settings",
        "agent_popi_share_bps",
        existing_type=sa.Integer(),
        server_default="7200",
    )
    op.drop_column("popi_settings", "security_target_active_credits")
    op.drop_column("popi_settings", "security_popi_share_bps")
    op.create_check_constraint(
        _BUCKET_SUM_CK_BARE,
        "popi_settings",
        "agent_popi_share_bps + generator_pobi_share_bps "
        "+ gate_slice_share_bps = 10000",
    )
    # Remove only rows inserted by this baseline seed so downgrading past
    # earlier popi_capabilities track constraints (e.g., a27e9b5c4d18) succeeds
    # cleanly without disturbing operator-created or receipt-minted rows.
    conn = op.get_bind()
    delete_stmt = sa.text(
        """
        DELETE FROM popi_capabilities
        WHERE created_by = :created_by
          AND slug = :slug
        """
    )
    for entry in _BASELINE_CAPABILITIES:
        conn.execute(
            delete_stmt,
            {"created_by": _SEED_CREATED_BY, "slug": entry["slug"]},
        )
