import { useRef } from "react";

import AnswerSentence from "./AnswerSentence.jsx";
import Attribution from "./Attribution.jsx";
import Clarify from "./Clarify.jsx";
import Context from "./Context.jsx";
import DataTable from "./DataTable.jsx";
import Evidence from "./Evidence.jsx";
import GrainToggle from "./GrainToggle.jsx";
import ReadAs, { otherNotes } from "./ReadAs.jsx";
import Refusal from "./Refusal.jsx";

/** An answer, whichever of the three kinds it turned out to be. */
export default function Result({ answer, suggestions, busy, refreshing = false, onAsk, onPage, onExpand, pageSize, onPageSize }) {
  const evidenceRef = useRef(null);
  if (!answer) return null;

  // The service decides whether a shared link now reads differently; the client
  // used to diff two parse objects to find out.
  const parseChanged = answer.shared?.parse_changed ? (answer.shared.parse_change ?? []) : [];

  if (answer.status === "clarify") {
    return (
      <>
        <ParseChange changes={parseChanged} />
        <Clarify answer={answer} onAsk={onAsk} />
      </>
    );
  }

  if (answer.status === "cannot_answer") {
    return (
      <>
        <ParseChange changes={parseChanged} />
        <Refusal answer={answer} suggestions={suggestions} onAsk={onAsk} onPage={onPage} busy={busy} refreshing={refreshing} pageSize={pageSize} onPageSize={onPageSize} />
      </>
    );
  }

  const evidence = answer.evidence;
  const ranked = Boolean(evidence?.expandable_by);
  const aggregate = answer.aggregate ?? {};
  const rows = aggregate.rows ?? [];
  const grain = evidence?.grain === "series" ? "series" : "maps";

  // The rows land below the ranking, which on a phone is well off the screen: a press that changes only what is out
  // of sight looks like nothing happened. Where the reader can already see them, the page stays put.
  const showRows = (id, row) => {
    onExpand?.(id, row);
    const top = evidenceRef.current?.getBoundingClientRect().top;
    if (top === undefined || (top >= 0 && top < window.innerHeight * 0.7)) return;
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    evidenceRef.current.scrollIntoView?.({ behavior: still ? "auto" : "smooth", block: "start" });
  };

  return (
    <article className="answer" data-testid="answer">
      <AnswerSentence sentence={answer.sentence} onAsk={onAsk} />
      <ReadAs readAs={answer.read_as} />
      <GrainToggle answer={answer} onAsk={onAsk} busy={busy} />
      <ParseChange changes={parseChanged} />
      <Context coverage={answer.coverage} notes={otherNotes(answer.notes, answer.read_as)} resultsOnly={answer.results_only} limitations={answer.limitations} />

      {rows.length ? (
        <section className="aggregate" data-testid="aggregate">
          {/* keyed: a card opened in one answer is not open in the next */}
          <DataTable
            key={answer.slug ?? answer.question}
            rows={rows}
            columns={aggregate.columns ?? []}
            caption={aggregate.description}
            expandedId={evidence?.expanded_for?.id}
            onExpand={ranked ? showRows : null}
            expandLabel={`See ${grain}`}
            rankedBy={aggregate.ranked_by}
          />
          {ranked ? (
            <p className="muted" data-testid="expand-hint">
              Showing the rows behind{" "}
              <b>{evidence?.expanded_for?.name ?? evidence?.expanded_for?.id}</b>. Pick another row to see its {grain}.
            </p>
          ) : null}
        </section>
      ) : null}

      <Evidence
        sectionRef={evidenceRef}
        evidence={evidence}
        busy={busy}
        refreshing={refreshing}
        onPage={onPage}
        onAsk={onAsk}
        pageSize={pageSize}
        onPageSize={onPageSize}
      />
      <Attribution attribution={answer.attribution} />
    </article>
  );
}

/**
 * A shared link re-runs against current data, so the question can be read
 * differently today than it was when the link was made. Saying so is the point:
 * silently answering something else is the failure mode.
 */
function ParseChange({ changes }) {
  if (!changes?.length) return null;
  return (
    <p className="parse-change" data-testid="parse-change" role="status">
      <b>This link is being read differently than when it was shared.</b> {changes.join("; ")}. The answer below is the
      current reading, against current data.
    </p>
  );
}
