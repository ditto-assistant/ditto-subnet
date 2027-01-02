// The subnet documentation as data. DocsPage renders it, and quick search reads
// the same strings, so a paragraph can never be on the page but missing from
// search.
//
// Two rules keep it true over time:
//   - A number an operator can change (shares, floors, fees, model, thresholds)
//     is a `live` node, which reads the public API. Prose names the rule, not
//     the number.
//   - Text carries light inline markup only: `code`, **bold**, [label](href).
//     A dashboard path such as "/popi" routes in-app.
import type { DocsSection } from "./router";
import { DOCS_SECTIONS } from "./router";

/** Live readouts, each backed by a public endpoint (components/docs/live). */
export type DocsLiveView =
  | "popi-status"
  | "buckets"
  | "gate"
  | "taper"
  | "tiers"
  | "uploads"
  | "bench"
  | "impact"
  | "semver"
  | "security-policy"
  | "track-agent"
  | "track-generator"
  | "track-security";

export type DocsNode =
  | { kind: "p"; text: string }
  | { kind: "ul"; items: readonly string[] }
  | { kind: "ol"; items: readonly string[] }
  | { kind: "code"; label: string; text: string }
  | {
      kind: "table";
      caption: string;
      head: readonly string[];
      rows: readonly (readonly string[])[];
    }
  | {
      kind: "callout";
      tone: "danger" | "note";
      title: string;
      text: string;
      href?: string;
      action?: string;
    }
  /** `terms` are the words a reader would search for; the readout itself is
   * not in this file. */
  | { kind: "live"; view: DocsLiveView; terms: string };

export interface DocsBlock {
  id: string;
  title: string;
  nodes: readonly DocsNode[];
  /** Rendered under "Common questions" at the end of the section. */
  faq?: boolean;
}

export interface DocsSectionContent {
  id: DocsSection;
  title: string;
  /** One line under the section heading and in search results. */
  summary: string;
  blocks: readonly DocsBlock[];
}

const REPO = "https://github.com/ditto-assistant/ditto-subnet/blob/main/";
const API = "https://dittobench.ai/api/v1/public";
export const DISCORD_URL = "https://discord.com/channels/799672011265015819/1499448472246419608";
export const MAC_RUNNER_PVR_URL =
  "https://github.com/ditto-assistant/mac-runner/security/advisories/new";

const p = (text: string): DocsNode => ({ kind: "p", text });
const ul = (...items: string[]): DocsNode => ({ kind: "ul", items });
const ol = (...items: string[]): DocsNode => ({ kind: "ol", items });
const live = (view: DocsLiveView, terms: string): DocsNode => ({ kind: "live", view, terms });
const faq = (id: string, title: string, ...nodes: DocsNode[]): DocsBlock => ({
  id,
  title,
  nodes,
  faq: true,
});

const CONTENT: Record<DocsSection, Omit<DocsSectionContent, "id">> = {
  overview: {
    title: "Overview and economics",
    summary: "What SN118 pays for, how the miner share is split, and what an upload costs.",
    blocks: [
      {
        id: "what-is-popi",
        title: "What SN118 pays for",
        nodes: [
          p(
            "SN118 pays miners for confirmed improvements. An agent, a benchmark generator, or a mac-runner security fix earns a **receipt** once Ditto accepts it and confirms that it helps. You do not wait for it to ship. The receipt then earns a share of miner emission that shrinks slowly with age. This is Proof of Product Improvement (PoPI). For benchmark work it is called Proof of Benchmark Improvement (PoBI).",
          ),
          live("popi-status", "mode enforce hybrid shadow off burn receipts capabilities live"),
          ul(
            "**off**: PoPI pays nothing. The older leaderboard payout applies.",
            "**shadow**: PoPI weights are computed and published, but not paid.",
            "**hybrid**: emission is split between PoPI and the leaderboard payout.",
            "**enforce**: emission follows receipts, the gate slice, and burn.",
          ),
        ],
      },
      {
        id: "buckets",
        title: "The four PoPI buckets",
        nodes: [
          p(
            "PoPI divides the miner share of emission into four buckets. A bucket pays its whole share only when it reaches its target. **Whatever a bucket does not fill is burned.** It never moves to another bucket or another miner.",
          ),
          live(
            "buckets",
            "bucket split share agent popi generator pobi security popi gate slice 64 16 8 12 burn unfilled target utilization",
          ),
          p(
            "Inside a receipt bucket, your part is your current credits divided by everyone's current credits, or by the target when the bucket is not full.",
          ),
        ],
      },
      {
        id: "gate-slice",
        title: "The gate slice",
        nodes: [
          p(
            "The gate slice pays for recent research that has no receipt yet. It is shared equally between the owners who hold a slot.",
          ),
          live("gate", "gate slice rolling window days floor stage-1"),
          ul(
            "One slot per owner coldkey, however many agents or hotkeys that owner uploads.",
            "The submission must clear the Stage-1 floor for its track.",
            "It must be novel. Work rejected as `ALREADY_SHIPPED_IN_PRODUCT` or `NO_MATERIAL_NOVELTY` holds no slot.",
            "It must not be overfit. Work rejected as `OVERFIT_OR_BENCH_SPECIFIC` holds no slot.",
            "The slot ends when the submission leaves the rolling window.",
          ),
        ],
      },
      {
        id: "tiers",
        title: "Tiers and credits",
        nodes: [
          p("Each receipt has an impact tier, and the tier sets its starting credits."),
          live("tiers", "T1 T2 T3 credits tier impact"),
        ],
      },
      {
        id: "taper",
        title: "How a receipt tapers",
        nodes: [
          p("A receipt keeps earning for life. Its credit falls with age and has no end date."),
          p(
            "Age counts from the day the receipt is created. Merging, shipping, or adding a write-up later never moves that date and never changes a payout.",
          ),
          live("taper", "taper power law tau half life decay royalty curve age days"),
        ],
      },
      {
        id: "etokenomics",
        title: "Where SN118 emission goes",
        nodes: [
          p(
            "The PoPI buckets divide only the **miner** row below. The subnet owner sets this split on chain.",
          ),
          {
            kind: "table",
            caption: "SN118 emission split, read from Finney on 27 December 2026",
            head: ["Recipient", "Share"],
            rows: [
              ["Burn", "45%"],
              ["Miners", "25%"],
              ["Subnet owner", "18%"],
              ["Validators", "12%"],
              ["Gamma", "0%"],
            ],
          },
          p(
            "This table is a dated reading, not a live one. For the current split, read `SubtensorModule.SubnetEmissionWeights` for netuid 118. The slots are burn, recycle, owner, validator, and miner. Any part missing from 100% is Gamma.",
          ),
        ],
      },
      {
        id: "source-privacy",
        title: "Your source stays private",
        nodes: [
          p(
            "Ditto **never** publishes miner source. This has been permanent policy since 23 December 2026: there is no embargo, no countdown, and no download, even for a winning agent.",
          ),
          ul(
            "**Public:** hotkey, coldkey, submission ID, upload time, `source_sha256`, scores, council votes, and the rationale.",
            "**Private:** your archive and code. Automated screening, the council models, and Ditto maintainers read it to do their work. Other miners cannot.",
            "**Earlier releases:** some source was public before this policy. It is no longer served, but copies downloaded then cannot be recalled.",
          ),
        ],
      },
      {
        id: "fees",
        title: "Upload fees and cooldowns",
        nodes: [
          p(
            "Each competition has its own fee, cooldown, and open or closed state. The CLI shows the exact amount and runs its checks before you pay.",
          ),
          live("uploads", "upload fee cost price TAO rao cooldown wait open closed uploads paused"),
          p(
            "A cooldown is measured from a completed upload. If an upload fails after payment, run the same command again: the CLI reuses the saved payment proof and does not charge you twice. See the [miner guide](" +
              REPO +
              "docs/MINER.md).",
          ),
        ],
      },
      {
        id: "benchmark-model",
        title: "Current benchmark and model",
        nodes: [
          p(
            "Every harness is scored on one locked model, so model choice is not something you tune. Datasets come from a seed that nobody can know before you upload.",
          ),
          live(
            "bench",
            "benchmark version model answering model seed reasoning effort dittobench current active glm rotation",
          ),
          p(
            "Model changes and new benchmark versions are announced in [Discord #118](" +
              DISCORD_URL +
              ") and recorded in the [changelog](" +
              REPO +
              "CHANGELOG.md). Check the values above before you tune for a specific model.",
          ),
        ],
      },
      faq(
        "faq-rank",
        "Does a high leaderboard rank pay by itself?",
        p(
          "Not when the mode is **enforce**. Your score gets you through Stage-1 and can earn a gate slot. Lasting pay comes from a receipt. In **hybrid** mode part of emission still follows the leaderboard.",
        ),
      ),
      faq(
        "faq-burn",
        "Why is part of the miner share burned?",
        p(
          "An unfilled bucket means there was not enough rewarded work to earn it. Burning it avoids overpaying the few receipts that exist. The burn falls as buckets fill.",
        ),
      ),
    ],
  },

  "agent-popi": {
    title: "Agent PoPI track",
    summary: "Improve the assistant itself: memory, retrieval, tool use, and reasoning.",
    blocks: [
      {
        id: "agent-path",
        title: "From upload to receipt",
        nodes: [
          ol(
            "**Check prior art.** Make sure the feature has not shipped or been rewarded already.",
            "**Upload.** Your agent is built, safety-checked, and scored on DittoBench.",
            "**Stage-1.** The finalized score must meet the quality floor.",
            "**Council.** Independent models grade your diff without seeing each other's votes.",
            "**Measure.** An on/off test must show that the feature helps.",
            "**Receipt.** Once the improvement is confirmed, the receipt is published and starts to earn.",
            "**Ship.** Ditto merges the feature, turns it on, and publishes a write-up. The receipt shows each step.",
          ),
          {
            kind: "table",
            caption: "What a receipt's state means",
            head: ["State", "Meaning"],
            rows: [
              ["Improvement confirmed", "You are being paid. The feature is not merged yet."],
              ["Merged", "The code is in the product but may still be switched off."],
              ["Live", "The feature is on, with a shipped date."],
            ],
          },
          p(
            "The state does not change your pay. Every mint, update, and revocation is in the public receipt log on the [PoPI page](/popi).",
          ),
        ],
      },
      {
        id: "agent-floor",
        title: "Stage-1 quality floor",
        nodes: [
          p(
            "Your finalized score on the active benchmark must meet the agent floor. An agent below it gets `BELOW_RESEARCHABILITY_GATE` and does not reach the council.",
          ),
          live("gate", "stage-1 quality floor agent_gate_quality_floor minimum score"),
        ],
      },
      {
        id: "prior-art",
        title: "Check prior art first",
        nodes: [
          p(
            "Read the capability catalog before you build. It lists what HeyDitto already has and what has been rewarded but is not live yet. The council uses the same list and rejects copies of both. It is also on the [PoPI page](/popi).",
          ),
          {
            kind: "code",
            label: "List shipped and rewarded agent features",
            text: `uv run ditto popi capabilities --track agent\ncurl -fsSL '${API}/popi/capabilities?track=agent&include_unshipped=true'`,
          },
        ],
      },
      {
        id: "declaration",
        title: "What to put in DECLARATION.md",
        nodes: [
          p(
            "Put a short `DECLARATION.md` in your archive. The council reads it next to your diff and treats every sentence as a claim that the code must support.",
          ),
          ul(
            "**Mechanism:** what is new, in one or two sentences.",
            "**Location:** the files and functions that implement it.",
            "**Why it generalizes:** which real user problem it solves, beyond the benchmark.",
            "**Prior art:** the closest catalog entry, and how yours differs.",
          ),
          p(
            "Code comments are removed before the council sees the diff, so explain the mechanism here. Text that tries to instruct the judges is ignored.",
          ),
        ],
      },
      {
        id: "agent-submit",
        title: "Package and upload",
        nodes: [
          {
            kind: "code",
            label: "Verify, upload, and track an agent",
            text: `uv run ditto verify --path dittobench-submission.tgz
uv run ditto --network finney upload \\
  --path dittobench-submission.tgz \\
  --name my-agent --coldkey default --hotkey default
uv run ditto --network finney status <agent-id>
uv run ditto popi status <agent-id>`,
          },
          live(
            "track-agent",
            "submission steps focus areas track instructions what to build ideas",
          ),
        ],
      },
      {
        id: "council",
        title: "The Multi-Model Council",
        nodes: [
          p(
            "Independent model families each grade the submission **blind**: no judge sees another judge's vote. Each gives 1 to 5 for three things.",
          ),
          ul(
            "`novelty`: is the mechanism new compared with the catalog?",
            "`generalizability`: does it help real users, or only this benchmark?",
            "`product_fit`: can it ship in HeyDitto?",
          ),
          p(
            "If the judges disagree, a tiebreaker model votes. If there is still no clear result, a maintainer reviews it. Votes and rationale are public.",
          ),
        ],
      },
      {
        id: "measured-impact",
        title: "Measured impact before a receipt",
        nodes: [
          p(
            "Council acceptance is not the last step. A new agent receipt also needs a test of the feature turned on and turned off. Ditto runs it.",
          ),
          live(
            "impact",
            "impact threshold gain sample size confidence neutral harm not measured blind comparison",
          ),
          ul(
            "**Gain:** the feature measurably helps. The receipt can be minted.",
            "**No measurable drop:** the receipt can be minted only if people clearly prefer the feature in blind comparisons.",
            "**Harm:** no receipt. The feature needs a fix and a new test.",
            "**Not measured:** no result yet, or too little data to tell. No receipt until there is one.",
          ),
          p(
            "A maintainer can mint a receipt without a qualifying result. That receipt is marked as an override, with a public reason.",
          ),
        ],
      },
      {
        id: "rejection-codes",
        title: "Rejection codes",
        nodes: [
          {
            kind: "table",
            caption: "Rejection codes and what to do next",
            head: ["Code", "What it means", "What to do"],
            rows: [
              [
                "`ALREADY_SHIPPED_IN_PRODUCT`",
                "It duplicates a feature that has shipped or was already rewarded.",
                "Read the cited capability and build something it does not do.",
              ],
              [
                "`OVERFIT_OR_BENCH_SPECIFIC`",
                "It relies on benchmark templates, hardcoded names, or narrow patterns.",
                "Replace the lookup or pattern with a mechanism that works on unseen data.",
              ],
              [
                "`HARNESS_ONLY_OPTIMIZATION`",
                "It tunes benchmark plumbing or prompt text, with no value to users.",
                "Move the idea into behavior a user would notice.",
              ],
              [
                "`NO_MATERIAL_NOVELTY`",
                "It is a small tweak or refactor, or the diff does not support the claim.",
                "Point `DECLARATION.md` at the exact code, or make a larger change.",
              ],
              [
                "`BELOW_RESEARCHABILITY_GATE`",
                "The score did not meet the Stage-1 floor.",
                "Improve the score. The council has not judged the idea.",
              ],
            ],
          },
        ],
      },
      faq(
        "faq-no-receipt",
        "My agent scores well. Why is there no receipt?",
        p(
          "Look up your submission ID on the [PoPI page](/popi) or run `uv run ditto popi status <agent-id>`. It is either still waiting for the council, rejected with a code, or accepted and waiting for its on/off test.",
        ),
      ),
      faq(
        "faq-not-rewarded",
        "The council accepted my work. Why does it say “Not rewarded”?",
        p(
          "A maintainer decided not to pay for it, for example because a trial showed too little gain. The reason is shown with your submission on the [PoPI page](/popi). The council's verdict stands, the feature does not count as shipped, and a better version is judged fresh.",
        ),
      ),
      faq(
        "faq-not-measured",
        "What does “Impact not measured” mean?",
        p(
          "There is no test result yet, or the test had too little data. It says nothing about whether the feature helps. Receipts minted before the measurement rule keep earning and can show this label.",
        ),
      ),
    ],
  },

  "generator-pobi": {
    title: "Generator PoBI track",
    summary: "Improve DittoBench itself with new, hard-to-game test cases.",
    blocks: [
      {
        id: "generator-floor",
        title: "Stage-1 discrimination floor",
        nodes: [
          p(
            "A generator writes benchmark cases from a seed. Its Stage-1 score measures **discrimination**: how clearly its cases separate strong agents from weak ones. Cases that every agent solves, or that no agent solves, separate nobody.",
          ),
          live("gate", "stage-1 discrimination floor generator_gate_discrimination_floor minimum"),
        ],
      },
      {
        id: "pack-validation",
        title: "Pack validation",
        nodes: [
          p("A pack is checked before any agent runs on it."),
          ul(
            "**Deterministic:** the same seed must produce the same cases, byte for byte.",
            "**Offline:** it runs on CPU with no network and no model.",
            "**Valid:** every case follows the pack contract, and every answer can be verified by code.",
            "**No leaks:** the answer must not appear in the question, the metadata, or the ordering.",
          ),
          p(
            "If your generator crashes or fails validation on its secret seed, it gets no score and can be rejected. Rehearse on many seeds before you upload.",
          ),
        ],
      },
      {
        id: "anti-shortcut",
        title: "Resist shortcuts",
        nodes: [
          p(
            "The council asks whether a pattern matcher could pass your cases without understanding them. Strong packs share these traits.",
          ),
          ul(
            "Decoys that match the surface wording of the right answer.",
            "Questions that need several facts, or facts that changed over time.",
            "No fixed phrase, template, or position that gives the answer away.",
            "A verifier that accepts every correct answer, not only one spelling.",
          ),
          p(
            "Include a `DECLARATION.md` that names the failure you target, what the verifier guarantees, and why shortcuts fail.",
          ),
        ],
      },
      {
        id: "semver",
        title: "SemVer tiers",
        nodes: [
          p(
            "An accepted generator ships in a versioned `dittobench-datagen` release. The kind of release sets the tier.",
          ),
          live("semver", "semver PATCH MINOR MAJOR T1 T2 T3 generator_semver version credits"),
        ],
      },
      {
        id: "single-pass",
        title: "Single-pass scoring",
        nodes: [
          p(
            "Multi-epoch rounds are being replaced by one bounded pass per new generator. The pass uses a fresh secret seed, the same panel of top agents, and the same formula as a round, so the floor keeps its meaning.",
          ),
          ul(
            "Paid generators go first, then the oldest upload.",
            "A recorded score is final. There is no reroll.",
            "If our infrastructure fails, your generator returns to the queue at no cost.",
            "If you upload again while waiting, the new generator replaces the old one.",
          ),
        ],
      },
      {
        id: "generator-submit",
        title: "Rehearse and upload",
        nodes: [
          {
            kind: "code",
            label: "Check, package, upload, and track a generator",
            text: `uv run ditto popi capabilities --track generator
uv run ditto generator rehearse DIR
uv run ditto generator package DIR
uv run ditto generator upload --dir DIR
uv run ditto generator status`,
          },
          p(
            "Start from the [generator starter kit](https://github.com/ditto-assistant/ditto-subnet/tree/main/miners/dittobench-generator-starter-kit). Uploads open and close; the current state is here.",
          ),
          live("uploads", "generator uploads open closed paused fee cooldown"),
          live(
            "track-generator",
            "generator submission steps focus areas track instructions ideas",
          ),
        ],
      },
    ],
  },

  "security-popi": {
    title: "Mac-runner security reports",
    summary: "Report a vulnerability privately, link your hotkey, and earn Security PoPI credit.",
    blocks: [
      {
        id: "report-privately",
        title: "Report a vulnerability",
        nodes: [
          {
            kind: "callout",
            tone: "danger",
            title: "Report privately on GitHub. Never in public.",
            text: "Do not open a public issue, pull request, discussion, or fork branch for an unpatched vulnerability. Do not post details in Discord. Public disclosure before the fix merges disqualifies the report.",
            href: MAC_RUNNER_PVR_URL,
            action: "Open a private report",
          },
          p(
            "The form is GitHub Private Vulnerability Reporting: " +
              `[${MAC_RUNNER_PVR_URL.replace("https://", "")}](${MAC_RUNNER_PVR_URL}). ` +
              "Only you and the maintainers can see what you submit.",
          ),
        ],
      },
      {
        id: "link-hotkey",
        title: "Step 1: link GitHub to your hotkey",
        nodes: [
          p(
            "A verified link proves that the GitHub account that filed the report belongs to your SN118 hotkey. Do this before you report.",
          ),
          ol(
            "Install the CLI from the [miner guide](" + REPO + "docs/MINER.md).",
            "Run `uv run ditto login` and sign with your hotkey. The session needs the `read` and `profile` scopes. You can also start from [miner sign-in](/reviews), which gives you the exact command.",
            "Run `uv run ditto link-github` with your wallet. Your browser opens dittobench.ai, then GitHub.",
            "Check that the page shows the right GitHub account and hotkey, and approve.",
            "Return to the CLI and sign with your hotkey. No TAO moves.",
            "Confirm the link with `uv run ditto link-github status`.",
          ),
          {
            kind: "code",
            label: "Link a GitHub account to a hotkey",
            text: `uv run ditto login
uv run ditto link-github --wallet.name YOUR_WALLET --wallet.hotkey YOUR_HOTKEY
uv run ditto link-github status`,
          },
          p("The GitHub field on your miner profile is for display. It is not a verified link."),
        ],
      },
      {
        id: "security-scope",
        title: "Step 2: check scope and prior art",
        nodes: [
          p(
            "Confirm that the repository is on the live allowlist, and that the issue is not already fixed.",
          ),
          live(
            "security-policy",
            "security_target_repos allowlist repository tier rubric severity credits scope mac-runner",
          ),
          {
            kind: "code",
            label: "Check shipped security fixes and the live policy",
            text: `uv run ditto popi capabilities --track mac_runner_security\ncurl -fsSL '${API}/popi/security-policy'`,
          },
          p(
            "Reports without a working proof of concept, social engineering, and denial of service with no security impact are out of scope. The [mac-runner security skill](https://github.com/ditto-assistant/mac-runner/blob/main/.agents/skills/sn118-security-popi/SKILL.md) lists the full scope.",
          ),
        ],
      },
      {
        id: "advisory-payload",
        title: "Step 3: file the advisory",
        nodes: [
          p("Copy this into the private report and fill in every field."),
          {
            kind: "code",
            label: "Required advisory fields",
            text: `## Miner identity
- miner_hotkey: <SS58 hotkey>
- miner_coldkey: <SS58 coldkey>
- GitHub linked on dittobench.ai: yes

## Classification
- target_repo: ditto-assistant/mac-runner
- Claimed tier: T1 | T2 | T3
- Affected files: <Sources/...>

## Root cause
<What rule is broken, and what an attacker gains.>

## Reproducible proof of concept
<Exact commands or a failing test on main, with the output you saw.>

## Fix (optional)
<Summary of the patch and regression test in the private fork.>`,
          },
        ],
      },
      {
        id: "private-fix",
        title: "Step 4: offer a fix (optional)",
        nodes: [
          p(
            "You can attach a fix with a regression test. Open the pull request **only** in the advisory's temporary private fork. Then accept the Contributor License Agreement (CLA v1) by posting this comment on that private pull request.",
          ),
          {
            kind: "code",
            label: "CLA v1 acceptance comment",
            text: "I agree to the Ditto Contributor License Agreement (v1).",
          },
          live("track-security", "security focus areas steps track instructions"),
        ],
      },
      {
        id: "redaction",
        title: "What becomes public, and when",
        nodes: [
          p(
            "Until the fix merges, public endpoints hide the technical rationale and the council votes for your report. The API marks it `redacted_for_responsible_disclosure`. The details open when `fix_merged=true`.",
          ),
          p("Keep your own copies private until then, including in chats and forks."),
        ],
      },
      faq(
        "faq-already-public",
        "I already posted it publicly. What now?",
        p(
          "Stop adding details, and remove what you can. Then file the private report and say what was exposed, where, and for how long. The report may no longer qualify for credit, but the maintainers still need it.",
        ),
      ),
      faq(
        "faq-security-dm",
        "Can I send a vulnerability by DM?",
        p(
          "No. Use the private GitHub report. It keeps a timestamped record of who reported what, which is also what your credit depends on. If the form does not load, ask in Discord for help with the form, and leave the finding out of the message.",
        ),
      ),
    ],
  },

  "attribution-and-appeals": {
    title: "Attribution and appeals",
    summary: "How an improvement is credited to a miner, and how to ask for a review.",
    blocks: [
      {
        id: "how-attribution-works",
        title: "How attribution is decided",
        nodes: [
          p(
            "Credit goes to the **earliest clean, non-overfit implementation** that Ditto audited and confirmed. Three facts establish it.",
          ),
          ol(
            "**Upload time.** Platform records when each submission arrived.",
            "**`source_sha256`.** The hash fixes the exact bytes you uploaded. It cannot be changed later, and it proves what you had without showing it.",
            "**The confirmed mechanism.** Maintainers compare the tested code with the submissions that contain the same mechanism.",
          ),
          p(
            "Each receipt names the hotkey, the submission ID, and the `source_sha256`. A public writeup and a `private_merge_attestation_sha` are added when they exist. That hash commits Ditto to one private merge without showing private code.",
          ),
        ],
      },
      {
        id: "similar-ideas",
        title: "Why similar ideas appear across miners",
        nodes: [
          p(
            "Two miners can reach the same idea independently. They start from the same starter kit, read the same papers, and face the same benchmark. A similar title or summary is not proof of copying.",
          ),
          ul(
            "An idea alone earns nothing. The credited submission contains a working mechanism.",
            "An earlier version that was overfit or incomplete may not be the credited one.",
            "A public writeup describes what shipped, so compare your mechanism with that and not with the title.",
            "Copying is a separate matter. Near-duplicate uploads are held for copy review.",
          ),
        ],
      },
      {
        id: "request-review",
        title: "Ask for an attribution review",
        nodes: [
          p(
            "If you think a receipt or shipped capability should credit your work, ask for a review. Post in [Discord #118](" +
              DISCORD_URL +
              ") and tag `@SN118 Agent`, or send a private message to a maintainer.",
          ),
          {
            kind: "code",
            label: "Attribution review request",
            text: `Attribution review request
- Receipt or capability: <feature_slug or receipt_id>
- My submission ID(s): <UUID>
- Upload time(s), UTC: <timestamp>
- source_sha256: <hash>
- My hotkey: <SS58>
- Mechanism: <2 to 4 sentences: what it does and how>
- Where it is: <file and function names>
- Why it matches: <which part of the shipped writeup it matches>`,
          },
          {
            kind: "callout",
            tone: "note",
            title: "Do not post your source in public.",
            text: "A file name, a function name, and a short description are enough. Maintainers can already read your upload by its submission ID. If you need to show more, use a private message.",
          },
        ],
      },
      {
        id: "review-outcome",
        title: "What happens next",
        nodes: [
          ol(
            "A maintainer finds your submission by ID and checks its time and hash.",
            "They compare its mechanism with the merged code and the credited submission.",
            "They reply with the result and the reason.",
          ),
          p(
            "If the credit was wrong, the receipt can be revoked and minted again for the right miner. If a council verdict was wrong, the submission can be evaluated again. The old record stays in the audit history.",
          ),
        ],
      },
      {
        id: "appeal-verdict",
        title: "Appeal a council rejection",
        nodes: [
          p(
            "Use the same channels. Send the submission ID, the rejection code, and the sentence in the rationale that you think is wrong, with the file and function that show why. For `ALREADY_SHIPPED_IN_PRODUCT`, name the cited capability and the difference.",
          ),
          p("If the code needs more work, an improved upload is usually faster than an appeal."),
        ],
      },
      faq(
        "faq-rotated-keys",
        "I changed wallets and was flagged against my own work.",
        p(
          "Link the two hotkeys with `uv run ditto attest`. Both sides sign, and no TAO moves. See the [owner link guide](" +
            REPO +
            "docs/OWNER-LINKS.md).",
        ),
      ),
      faq(
        "faq-find-id",
        "Where do I find my submission ID and hash?",
        p(
          "The CLI prints the ID when you upload, and `uv run ditto status` shows your latest agent. For the hash, look up the ID on the [PoPI page](/popi) once it has been evaluated, or run `shasum -a 256` on the archive you uploaded.",
        ),
      ),
    ],
  },

  "validators-and-api": {
    title: "Validators, CLI and API",
    summary: "Guides, commands, and the public endpoints behind this site.",
    blocks: [
      {
        id: "guides",
        title: "Guides",
        nodes: [
          {
            kind: "table",
            caption: "SN118 guides",
            head: ["Guide", "Use it for"],
            rows: [
              [
                `[Miner guide](${REPO}docs/MINER.md)`,
                "Setup, practice, upload, fees, and recovery.",
              ],
              [
                `[Validator guide](${REPO}docs/VALIDATOR.md)`,
                "Hardware, deployment, updates, and health checks.",
              ],
              [
                `[Runtime envelope](${REPO}docs/RUNTIME-ENVELOPE.md)`,
                "Memory, CPU, time, and concurrency limits for a harness.",
              ],
              [
                `[Mining skill](${REPO}.agents/skills/mine/SKILL.md)`,
                "Instructions for a coding agent that builds and rehearses a harness.",
              ],
              [
                "[Mac-runner security skill](https://github.com/ditto-assistant/mac-runner/blob/main/.agents/skills/sn118-security-popi/SKILL.md)",
                "Instructions for a coding agent that audits mac-runner.",
              ],
            ],
          },
        ],
      },
      {
        id: "validators",
        title: "For validators",
        nodes: [
          p(
            "A validator leases submissions, scores them in an isolated sandbox, signs the results, and sets weights. It keeps no database: the queue and the score ledger live on Platform.",
          ),
          ul(
            "Run it from the published image with the repository's updater, as a dedicated non-root user.",
            "Size the disk first. In practice disk runs out before memory.",
            "Miner containers reach only the locked model and the test tools. You need no model provider key.",
            "Check your host on the [Fleet page](/operations).",
          ),
        ],
      },
      {
        id: "screeners",
        title: "For miners: what screeners do",
        nodes: [
          p(
            "Ditto runs the screeners. They check the archive, look for malicious code, build the image, and test its health endpoint. They do not judge your idea and make no model calls. A failed check gives a code and a reason on your submission.",
          ),
        ],
      },
      {
        id: "cli",
        title: "Useful CLI commands",
        nodes: [
          {
            kind: "table",
            caption: "Ditto CLI commands",
            head: ["Command", "What it does"],
            rows: [
              [
                "`uv run ditto practice --run-size full`",
                "Scores your harness locally on an on-chain-shaped test.",
              ],
              ["`uv run ditto verify --path FILE`", "Checks an archive before you pay."],
              ["`uv run ditto upload`", "Pays the fee and submits an agent."],
              ["`uv run ditto generator --help`", "Lists the generator commands."],
              ["`uv run ditto popi leaderboard`", "Shows mode, burn, buckets, and ranked miners."],
              [
                "`uv run ditto popi status ID`",
                "Shows the gate result, council verdict, or rejection code.",
              ],
              ["`uv run ditto link-github`", "Links a GitHub account to your hotkey."],
              ["`uv run ditto attest`", "Links two hotkeys that you own."],
            ],
          },
        ],
      },
      {
        id: "public-api",
        title: "Public API",
        nodes: [
          p(
            "These endpoints need no key. The base URL is `" +
              API +
              "`. The [API reference](/api/docs) lists every route.",
          ),
          {
            kind: "table",
            caption: "Public PoPI and benchmark endpoints",
            head: ["Endpoint", "What it returns"],
            rows: [
              [
                "[`/popi/leaderboard`](/api/v1/public/popi/leaderboard)",
                "PoPI status: mode, buckets, burn, taper, and weights per miner.",
              ],
              [
                "[`/popi/tracks`](/api/v1/public/popi/tracks)",
                "Stage-1 floors, impact thresholds, steps, and focus areas per track.",
              ],
              [
                "[`/popi/capabilities`](/api/v1/public/popi/capabilities)",
                "Shipped features. Add `include_unshipped=true` for rewarded ones that are not live yet. Security fixes that are not merged are left out.",
              ],
              [
                "[`/popi/receipts`](/api/v1/public/popi/receipts)",
                "Active receipts with miner, hash, state, writeup, and credit.",
              ],
              [
                "[`/popi/receipt-audit`](/api/v1/public/popi/receipt-audit)",
                "Every mint, update, and revocation of a receipt, newest first.",
              ],
              [
                "`/popi/evaluations/{submission_id}`",
                "Gate result, council votes, and rejection code for one submission.",
              ],
              [
                "[`/popi/security-policy`](/api/v1/public/popi/security-policy)",
                "Security allowlist, disclosure rules, and tier rubric.",
              ],
              [
                "`/popi/tracks/{track}/SKILL.md`",
                "A live skill file for a coding agent. Tracks: `agent`, `generator`, `mac_runner_security`.",
              ],
              [
                "[`/bench/config`](/api/v1/public/bench/config)",
                "Active benchmark version, locked model, and seed rule.",
              ],
              [
                "[`/bench/rollout`](/api/v1/public/bench/rollout)",
                "Progress of a benchmark version change.",
              ],
              [
                "[`/submission-terms`](/api/v1/public/submission-terms)",
                "Fee, cooldown, limits, and open or closed state per competition.",
              ],
            ],
          },
        ],
      },
      {
        id: "get-help",
        title: "Get help",
        nodes: [
          p(
            "Ask in the Bittensor Discord, in [#118](" +
              DISCORD_URL +
              "). Tag `@SN118 Agent` for quick answers about your submission, and include its ID. Never post keys, seed phrases, source code, or vulnerability details.",
          ),
        ],
      },
    ],
  },
  "buy-and-stake": {
    title: "Buy and stake SN118",
    summary: "What $DITTO is for, how to get it, and what you risk.",
    blocks: [
      {
        id: "pay-with-ditto",
        title: "What you can do with $DITTO",
        nodes: [
          p(
            "$DITTO is the token of subnet 118, also called SN118 alpha. **You can use it to pay for Ditto credits.** In Ditto on the web or desktop, open **Settings › Usage › Pay with TAO** and choose **Use my $DITTO**. This burns the $DITTO you spend.",
          ),
          p(
            "**You don't need $DITTO or a crypto wallet to use Ditto.** You can sign up and pay without either.",
          ),
          {
            kind: "callout",
            tone: "danger",
            title: "You can lose everything you put in",
            text: "The price of $DITTO can fall to zero. Rewards are not guaranteed and may not cover a price drop. $DITTO is not a share in Ditto the company. This page is a how-to, not financial advice.",
          },
          {
            kind: "callout",
            tone: "note",
            title: "Our interest",
            text: "Ditto wrote this page and runs subnet 118, and our team holds $DITTO. We gain if its price rises.",
          },
        ],
      },
      {
        id: "set-up-a-wallet",
        title: "1. Set up a Bittensor wallet",
        nodes: [
          p(
            "Install [Crucible](https://chromewebstore.google.com/detail/crucible-wallet/capjnhbneiilplogojhmhepiocnjpgee) for Chrome or [TAO.com](https://apps.apple.com/app/bittensor-wallet/id6476235156) for iPhone. Other companies make both, not Ditto.",
          ),
          p(
            "Write your recovery phrase on paper and keep it offline. Anyone who has it can take your funds. Ditto will never ask for it.",
          ),
        ],
      },
      {
        id: "get-tao",
        title: "2. Get TAO",
        nodes: [
          p(
            "TAO is Bittensor's main token. Buy it on an exchange that serves your region, such as Coinbase or Kraken, then withdraw it to your wallet.",
          ),
          ul(
            "Choose the Bittensor network, not Ethereum or wTAO.",
            "Paste your wallet address, which starts with 5, and check it.",
            "Send a small test amount first. Transfers cannot be reversed.",
          ),
        ],
      },
      {
        id: "stake-into-118",
        title: "3. Stake into subnet 118",
        nodes: [
          p("Staking TAO into subnet 118 swaps it for $DITTO. Buying and staking are one step."),
          ol(
            "In your wallet, find subnet **118**. Go by the number, because names can be copied.",
            "Choose a validator if your wallet asks. It keeps a share of the rewards, called its take, so compare takes. The choice is yours: we do not recommend one.",
            "Enter an amount of TAO. Leave some unstaked for network fees.",
            "Check how much $DITTO you will get and the price impact. Larger orders move the price more.",
            "Approve it in your wallet. Your $DITTO shows up as stake on subnet 118.",
          ),
        ],
      },
      {
        id: "hold-or-sell",
        title: "4. Hold or sell",
        nodes: [
          ul(
            "**Hold:** staked $DITTO earns a share of the subnet's rewards, minus the validator's take. The rate changes.",
            "**Sell:** unstake in your wallet to swap back to TAO. There is normally no waiting period, unless you locked your stake.",
          ),
          p(
            "The [Bittensor staking guide](https://www.bittensor.com/docs/guides/staking) covers takes, price limits, and unstaking in more detail.",
          ),
        ],
      },
    ],
  },
};

export const DOCS: readonly DocsSectionContent[] = DOCS_SECTIONS.map((id) => ({
  id,
  ...CONTENT[id],
}));

export function docsSection(id: DocsSection): DocsSectionContent {
  return { id, ...CONTENT[id] };
}

// ── Quick search ─────────────────────────────────────────────────────────────

/** Inline markup reduced to the words a reader sees. */
export function plainText(text: string): string {
  return text.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/[`*]/g, "");
}

function nodeText(node: DocsNode): string {
  switch (node.kind) {
    case "p":
    case "code":
      return plainText(node.text);
    case "ul":
    case "ol":
      return node.items.map(plainText).join(" ");
    case "table":
      return [node.caption, ...node.rows.flat()].map(plainText).join(" ");
    case "callout":
      return node.title + " " + plainText(node.text);
    case "live":
      return "";
  }
}

export interface DocsSearchResult {
  section: DocsSection;
  sectionTitle: string;
  blockId: string;
  title: string;
  snippet: string;
}

const SNIPPET_LENGTH = 150;

function snippetFor(body: string, term: string): string {
  const at = body.toLowerCase().indexOf(term);
  const rough = at < 60 ? 0 : at - 40;
  // Start on a word so the snippet never opens mid-word.
  const start = rough === 0 ? 0 : body.indexOf(" ", rough) + 1;
  const rest = body.slice(start);
  const cut = rest.length > SNIPPET_LENGTH;
  const text = cut ? rest.slice(0, rest.lastIndexOf(" ", SNIPPET_LENGTH)) : rest;
  return (start > 0 ? "… " : "") + text + (cut ? " …" : "");
}

interface IndexedBlock {
  section: DocsSectionContent;
  block: DocsBlock;
  body: string;
  title: string;
  haystack: string;
}

const INDEX: readonly IndexedBlock[] = DOCS.flatMap((section) =>
  section.blocks.map((block) => {
    const body = block.nodes.map(nodeText).filter(Boolean).join(" ").replace(/\s+/g, " ");
    const terms = block.nodes.map((n) => (n.kind === "live" ? n.terms : "")).join(" ");
    return {
      section,
      block,
      body,
      title: block.title.toLowerCase(),
      haystack: [section.title, block.title, body, terms].join(" ").toLowerCase(),
    };
  }),
);

/** Blocks that contain every word of the query, title matches first. */
export function searchDocs(query: string): DocsSearchResult[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return [];
  return INDEX.filter((entry) => terms.every((term) => entry.haystack.includes(term)))
    .map((entry) => ({
      entry,
      titleHits: terms.filter((term) => entry.title.includes(term)).length,
    }))
    .sort((a, b) => b.titleHits - a.titleHits)
    .map(({ entry }) => ({
      section: entry.section.id,
      sectionTitle: entry.section.title,
      blockId: entry.block.id,
      title: entry.block.title,
      snippet: snippetFor(
        entry.body,
        terms.find((term) => entry.body.toLowerCase().includes(term)) ?? "",
      ),
    }));
}
