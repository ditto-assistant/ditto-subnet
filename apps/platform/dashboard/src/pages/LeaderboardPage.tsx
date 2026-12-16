// The overview and full leaderboard share the selected benchmark version.
import type { JSX } from "solid-js";

import { CrownHistory } from "../components/board/CrownHistory";
import { LeaderboardBlock } from "../components/board/LeaderboardBlock";

export function LeaderboardPage(): JSX.Element {
  return (
    <section class="page active" data-page="leaderboard">
      <div id="leaderboard-page-host">
        <LeaderboardBlock mode="page" />
        <CrownHistory mode="page" />
      </div>
    </section>
  );
}
