// Source-release copy for a submission's artifact (monolith
// artifactReleaseCopy 3544–3585, artifactReleaseNote 3587–3592). Pure: the
// note/card components render these. The only defaulted consensus-adjacent
// literal in the dashboard lives here via lib/scoring.embargoHours (48h).
import { embargoHours } from "../../lib/scoring";
import { relTime, relTimeUntil } from "../../lib/format";

export interface ArtifactRelease {
  /** "available" | "embargoed" | "under_review" | "awaiting_quorum" |
   * "withheld" (subnet policy publishes no source) | other. */
  status?: string | null;
  bench_version?: number | null;
  embargo_hours?: number | null;
  available_at?: string | null;
  emission_confirmed_at?: string | null;
  /** Historical telemetry only; never starts the disclosure clock. */
  weight_confirmed_at?: string | null;
  download_available?: boolean | null;
  /** The subnet-wide emission-confirmation pipeline has paused (#2704). */
  pipeline_paused?: boolean | null;
  pipeline_paused_since?: string | null;
}

export interface ArtifactReleaseCopy {
  state: "available" | "embargoed" | "paused" | "under_review" | "awaiting_quorum" | "unavailable";
  label: string;
  detail: string;
}

export function artifactReleaseCopy(
  release: ArtifactRelease | null | undefined,
): ArtifactReleaseCopy | null {
  if (!release) return null;
  const hours = embargoHours(release);
  const bench = release.bench_version == null ? "" : " on Bench v" + release.bench_version;
  const earned = Boolean(
    release.emission_confirmed_at && Number.isFinite(Date.parse(release.emission_confirmed_at)),
  );
  if (release.status === "withheld") {
    return {
      state: "unavailable",
      label: "Source private",
      detail: "Submitted source stays private. The subnet does not publish miner source.",
    };
  }
  if (["available", "embargoed"].includes(release.status ?? "") && !earned) {
    const paused = release.pipeline_paused === true;
    return {
      // Paused is its own state so the activity table's stage note shows the
      // subnet-wide stall, not only the evidence card (#2704).
      state: paused ? "paused" : "unavailable",
      label: paused ? "Release pipeline paused" : "Awaiting winner earnings",
      detail:
        (paused
          ? "The subnet-wide pipeline that confirms winner emissions has paused" +
            (release.pipeline_paused_since
              ? " (last advanced " + relTime(release.pipeline_paused_since) + ")"
              : "") +
            ". Nothing is wrong with this submission: its privacy window starts once the pipeline resumes and confirms its earnings. "
          : "") +
        "Source stays private until this exact submission earns winner emissions in a completed tempo. A crown or positive revealed weights alone does not start the " +
        hours +
        "-hour privacy window.",
    };
  }
  if (release.status === "available") {
    return {
      state: "available",
      label: "Source public",
      detail:
        "This king's source" +
        bench +
        " cleared its " +
        hours +
        "-hour privacy window after this submission earned winner emissions in a completed tempo. The download link lasts five minutes.",
    };
  }
  if (release.status === "embargoed") {
    return {
      state: "embargoed",
      label: "Pending disclosure",
      detail: release.available_at
        ? "Source unlocks " +
          relTimeUntil(release.available_at) +
          ", " +
          hours +
          " hours after this submission earned winner emissions in a completed tempo" +
          bench +
          "."
        : "King-only source: unlocks " +
          hours +
          " hours after confirmed winner emissions in a completed tempo. Awaiting a release deadline.",
    };
  }
  if (release.status === "under_review") {
    const elapsed = Boolean(
      earned && release.available_at && Date.parse(release.available_at) <= Date.now(),
    );
    return {
      state: "under_review",
      label: "Held for review",
      detail:
        "Source stays private while review is active. If cleared, its privacy window after confirmed winner earnings still applies" +
        (elapsed ? ", so this source will be public immediately." : "."),
    };
  }
  if (release.status === "awaiting_quorum") {
    return {
      state: "awaiting_quorum",
      label: "Awaiting 3/3",
      detail:
        "Source remains private until three validators score the same benchmark version. Source is only ever released for the leaderboard king.",
    };
  }
  return {
    state: "unavailable",
    label: "Source private",
    detail:
      "Source is private: only the leaderboard king's source is ever released, and only after it earns winner emissions in a completed tempo and its privacy window ends. This submission has not qualified.",
  };
}

/** The stage-cell note renders only the externally meaningful states
 * (artifactReleaseNote 3587–3592, plus a paused pipeline); null hides it. */
export function artifactReleaseNote(
  release: ArtifactRelease | null | undefined,
): { state: string; text: string } | null {
  const copy = artifactReleaseCopy(release);
  if (!copy || ["available", "embargoed", "paused", "under_review"].indexOf(copy.state) < 0)
    return null;
  return {
    state: copy.state,
    text:
      copy.label +
      (copy.state === "embargoed" && release?.available_at
        ? " · Downloadable " +
          new Date(release.available_at).toLocaleString("en-US", {
            timeZone: "UTC",
            year: "numeric",
            month: "short",
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
            hour12: false,
          }) +
          " UTC"
        : ""),
  };
}
