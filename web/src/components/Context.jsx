/**
 * Coverage, notes and known limitations: where the reader is already looking.
 *
 * A leaderboard that covers 2025 and 2026 but not 2024 is not wrong, it is
 * partial, and the difference only matters if it is said next to the number. So
 * this sits between the sentence and the table. How loud it is depends on what
 * there is to say (owner, 2026-12-28: a boxed list of eighteen events above
 * every answer was a wall of text):
 *
 * - a stat missing from part of the slice gets the box and the full sentence;
 * - otherwise it is one quiet line: what is covered, and how many events have no
 *   player stats at all, with their names a tap away behind "Which ones?".
 *
 * The known limitations are the long explanations behind those lines, so they
 * sit behind a small "why?" that expands to the full text. Both are a native
 * <details>: keyboard and screen readers work, and neither needs state.
 */
export default function Context({ coverage, notes = [], resultsOnly = null, limitations = [] }) {
  const hasCoverage = coverage && coverage.stat_key && (coverage.maps_total ?? 0) > 0;
  const partial = hasCoverage && (coverage.coverage_pct ?? 0) < 100;
  const events = resultsOnly?.events ?? [];
  // not the sentence that lists those events, which "Which ones?" now holds, nor the service's own wording of the
  // partial-coverage line above it
  const others = (notes ?? []).filter(
    (note) =>
      !(events.length && note === resultsOnly.note) && !(partial && note.startsWith(`'${coverage.stat_key}' exists for `)),
  );
  if (!hasCoverage && !others.length && !events.length && !limitations?.length) return null;

  return (
    <section className={partial ? "context context--partial" : "context"} data-testid="context">
      {partial ? <PartialCoverage coverage={coverage} /> : null}

      {others.map((note) => (
        <p className="note" data-testid="note" key={note}>
          {note}
        </p>
      ))}

      <div className="context-line">
        {hasCoverage && !partial ? (
          <span className="coverage" data-testid="coverage">
            Covers {Number(coverage.maps_total).toLocaleString("en-GB")} map{coverage.maps_total === 1 ? "" : "s"}
            {coverage.seasons_with_stat?.length ? `, ${seasonSpan(coverage.seasons_with_stat)}` : null}.
          </span>
        ) : null}
        {events.length ? <MissingEvents events={events} missing={resultsOnly.missing} /> : null}
        {limitations?.length ? <Limitations limitations={limitations} /> : null}
      </div>
    </section>
  );
}

/** Seasons in a row read as a span; a gap is never papered over. */
function seasonSpan(seasons) {
  const years = [...seasons].map(Number).sort((a, b) => a - b);
  const inARow = years.every((year, index) => index === 0 || year === years[index - 1] + 1);
  return years.length > 2 && inARow ? `${years[0]}–${years.at(-1)}` : years.join(", ");
}

function MissingEvents({ events, missing = "player stats" }) {
  const bySeason = new Map();
  for (const event of events) {
    const season = event.season ?? "Other";
    bySeason.set(season, [...(bySeason.get(season) ?? []), event.name]);
  }
  const one = events.length === 1;
  return (
    <details className="missing-events" data-testid="missing-events">
      <summary>
        {events.length} event{one ? " has" : "s have"} no {missing}.{" "}
        <span className="summary-link">Which {one ? "one" : "ones"}?</span>
      </summary>
      <p>Only results are recorded for {one ? "this one, so it is" : "these, so they are"} not in this answer.</p>
      <dl>
        {[...bySeason].map(([season, names]) => (
          <div key={season}>
            <dt>{season}</dt>
            <dd>{names.join(", ")}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function Limitations({ limitations }) {
  return (
    <details className="limitations" data-testid="limitations">
      <summary aria-label={`Why: ${limitations.length} known limitation${limitations.length === 1 ? "" : "s"} of this data`}>
        <span aria-hidden="true" className="info-icon">
          i
        </span>{" "}
        why?
      </summary>
      {limitations.map((limitation) => (
        <p className="limitation" data-testid={`limitation-${limitation.id}`} key={limitation.id}>
          <b>{limitation.title}.</b> {limitation.note}
        </p>
      ))}
    </details>
  );
}

function PartialCoverage({ coverage }) {
  const pct = coverage.coverage_pct ?? 0;
  const withStat = coverage.seasons_with_stat ?? [];
  const without = coverage.seasons_without_stat ?? [];

  return (
    <p className="coverage coverage--partial" data-testid="coverage">
      <b>{coverage.stat_key}</b> is recorded on {Number(coverage.maps_with_stat ?? 0).toLocaleString("en-GB")} of{" "}
      {Number(coverage.maps_total ?? 0).toLocaleString("en-GB")} maps in this slice ({pct}%)
      {withStat.length ? <> · seasons with it: {withStat.join(", ")}</> : null}
      {without.length ? (
        <>
          {" "}
          · <span className="coverage-missing">missing in {without.join(", ")}</span>
        </>
      ) : null}{" "}
      · the ranking covers only the maps that have it
    </p>
  );
}
