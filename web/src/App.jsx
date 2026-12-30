import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, ask as askApi, askSlug, getSuggestions } from "./api.js";
import { useRoute } from "./router.js";
import QuestionBar from "./components/QuestionBar.jsx";
import Result from "./components/Result.jsx";
import Suggestions from "./components/Suggestions.jsx";
import { ErrorState, Loading } from "./components/States.jsx";
import GridEntry from "./grid/GridEntry.jsx";
import GridPage from "./grid/GridPage.jsx";

const DEFAULT_PAGE_SIZE = 25;

// A clarify pick, or a re-ask built from one, sends the API a question with a
// player:/team:/org: id spliced into it - that is the right thing to submit
// (it is what resolves a name that was ambiguous by name alone) and the wrong
// thing to ever show: nobody typed it, and it means nothing to read. The
// submitted text and the displayed text diverge exactly here, so this is the
// one place that decides which text the search box is allowed to show.
const ID_TOKEN = /\b(?:player|team|org):[A-Za-z0-9._-]+/;
const displayable = (text) => (typeof text === "string" && !ID_TOKEN.test(text) ? text : undefined);

// OWCS Grid is always reachable at /grid, and Muse points at it by default: a link in the masthead and one line
// under the landing page's question box. A build that sets VITE_GRID_NAV=false (web/.env.example) hides both,
// leaving Grid reachable only by its direct link.
const GRID_NAV = import.meta.env?.VITE_GRID_NAV !== "false";

// A question asked by id, as a link from OWCS Grid asks it ("player:<id> record"), in words: each id replaced by
// the name the service resolved it to. Undefined unless every id in it was resolved: half a translation would
// still show an id.
function namedQuestion(text, entities) {
  if (typeof text !== "string") return undefined;
  const names = new Map(
    Object.values(entities ?? {})
      .filter((entity) => entity?.entity_id && entity?.current_name)
      .map((entity) => [String(entity.entity_id).toLowerCase(), entity.current_name]),
  );
  let complete = true;
  const named = text.replace(new RegExp(ID_TOKEN.source, "g"), (token) => {
    const name = names.get(token.slice(token.indexOf(":") + 1).toLowerCase());
    if (!name) complete = false;
    return name ?? token;
  });
  return complete && named !== text ? named : undefined;
}

export default function App() {
  const [route, navigate] = useRoute();
  const [phase, setPhase] = useState("idle"); // idle | loading | ready | error
  const [refreshing, setRefreshing] = useState(false); // the answer stays, its rows are being fetched again
  const [answer, setAnswer] = useState(null);
  const [question, setQuestion] = useState("");
  const [error, setError] = useState(null);
  const [suggestions, setSuggestions] = useState(null);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const sizeRef = useRef(DEFAULT_PAGE_SIZE); // read inside callbacks that must not re-create on a change
  const inFlight = useRef(null);
  const retry = useRef(null); // whatever was being loaded last: a question, a shared link, a page of rows

  const onGrid = route.name === "grid";

  // Examples come from the service so they always have data behind them. The Grid page shows none, so a visitor
  // who only plays the grid never costs the service that query.
  useEffect(() => {
    if (onGrid) return undefined;
    const controller = new AbortController();
    getSuggestions({ signal: controller.signal })
      .then(setSuggestions)
      .catch(() => setSuggestions(null)); // examples are a nicety, never an error state
    return () => controller.abort();
  }, [onGrid]);

  const load = useCallback(
    async (run, { question: asked, keepPhase = false, nameIds = false, toLink = null } = {}) => {
      inFlight.current?.abort();
      retry.current = () => load(run, { question: asked, nameIds, toLink });
      const controller = new AbortController();
      inFlight.current = controller;
      if (!keepPhase) setPhase("loading");
      setRefreshing(keepPhase);
      setError(null);
      const shown = displayable(asked);
      if (shown !== undefined) setQuestion(shown);
      try {
        const payload = await run(controller.signal);
        if (controller.signal.aborted) return null;
        setAnswer(payload);
        // The API echoes back exactly what was submitted, ids included, so it
        // is not a display source either - only update the box when what came
        // back is itself human-readable; otherwise leave whatever is showing.
        const echoed = displayable(payload.question);
        if (echoed !== undefined) setQuestion(echoed);
        else if (nameIds) {
          // a prefilled question by id: nobody typed it, so the box would be empty. Show it by name instead.
          const named = namedQuestion(payload.question ?? asked, payload.entities);
          if (named !== undefined) setQuestion(named);
        }
        setPhase("ready");
        // No link when the service saved none: the address must not go on naming the question before this one.
        if (toLink) navigate(payload.slug ? `/q/${payload.slug}` : "/", { replace: toLink === "replace" });
        return payload;
      } catch (thrown) {
        if (thrown instanceof ApiError && thrown.kind === "aborted") return null;
        setError(thrown instanceof ApiError ? thrown : new ApiError("server", String(thrown?.message ?? thrown)));
        setPhase("error");
        return null;
      } finally {
        if (inFlight.current === controller) setRefreshing(false); // else a newer load owns it
      }
    },
    [navigate],
  );

  const runQuestion = useCallback(
    (text) =>
      load((signal) => askApi({ question: text, pageSize: sizeRef.current, signal }), { question: text, toLink: "push" }),
    [load],
  );

  // A slug in the URL is the question; the answer is always recomputed.
  useEffect(() => {
    if (route.name !== "query") return;
    if (answer?.slug === route.slug && phase === "ready") return;
    // a shared link can be a question asked by id (one opened from OWCS Grid): show it by name, as the prefill does
    load((signal) => askSlug(route.slug, { pageSize: sizeRef.current, signal }), { nameIds: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route.name, route.slug]);

  const reload = useCallback(
    ({ page = 1, evidenceFor = null, size = sizeRef.current } = {}) => {
      const slug = answer?.slug ?? (route.name === "query" ? route.slug : null);
      const options = { page, pageSize: size, evidenceFor };
      // Paging keeps the current answer on screen; only the rows change.
      return load(
        (signal) =>
          slug
            ? askSlug(slug, { ...options, signal })
            : askApi({ question: answer?.question ?? question, ...options, signal }),
        { keepPhase: true },
      );
    },
    [answer, question, route, load],
  );

  const onPage = useCallback(
    (page) => reload({ page, evidenceFor: answer?.evidence?.expanded_for?.id ?? null }),
    [reload, answer],
  );
  // A different page size restarts at page 1: "page 3 of 25" has no meaning at another size.
  const onPageSize = useCallback(
    (size) => {
      sizeRef.current = size;
      setPageSize(size);
      return reload({ page: 1, evidenceFor: answer?.evidence?.expanded_for?.id ?? null, size });
    },
    [reload, answer],
  );
  const onExpand = useCallback((id) => reload({ page: 1, evidenceFor: id }), [reload]);

  // The landing page holds no answer. Whatever brings it back - the wordmark, Back, a retry with nothing to
  // retry - also cancels the question in flight, so an answer that arrives afterwards is dropped rather than
  // shown (or navigated to) on top of the page the reader chose.
  const reset = useCallback(() => {
    inFlight.current?.abort();
    inFlight.current = null;
    setRefreshing(false);
    setAnswer(null);
    setQuestion("");
    setError(null);
    setPhase("idle");
  }, []);

  // ...unless "/" is where an answer without a link has just been put.
  useEffect(() => {
    if (route.name === "home" && (!answer || answer.slug)) reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route.name, reset]);

  // A prefilled question (/?q=...), as a link from elsewhere can carry: asked exactly as if it had been typed and
  // submitted. It runs after the reset above, and the answer's /q/<slug> replaces this entry in the history, so
  // Back leaves the site instead of landing here and asking again.
  const prefilled = route.name === "home" ? new URLSearchParams(window.location.search).get("q")?.trim() || null : null;
  useEffect(() => {
    if (!prefilled) return;
    load((signal) => askApi({ question: prefilled, pageSize: sizeRef.current, signal }), {
      question: prefilled,
      nameIds: true,
      toLink: "replace",
    });
  }, [prefilled, load]);

  const goHome = useCallback(() => {
    reset();
    navigate("/");
  }, [reset, navigate]);

  const showLanding = route.name === "home" && phase === "idle";

  return (
    <div className={showLanding ? "app app--landing" : "app"}>
      <header className="masthead">
        <button type="button" className="wordmark" onClick={goHome}>
          OWCS Muse
        </button>
        <span className="beta-tag">beta</span>
        {GRID_NAV && !onGrid ? (
          <button type="button" className="masthead-link" onClick={() => navigate("/grid")} data-testid="grid-nav">
            Daily Grid
          </button>
        ) : null}
      </header>

      <main>
        {onGrid ? (
          <GridPage route={route} navigate={navigate} />
        ) : showLanding ? (
          <div className="landing">
            <QuestionBar onSubmit={runQuestion} autoFocus busy={phase === "loading"} />
            {GRID_NAV ? <GridEntry navigate={navigate} /> : null}
            <Suggestions suggestions={suggestions} onAsk={runQuestion} />
          </div>
        ) : (
          <>
            <QuestionBar value={question} onSubmit={runQuestion} busy={phase === "loading"} compact />
            {phase === "loading" && !answer ? <Loading question={question} /> : null}
            {phase === "loading" && answer ? (
              // a new question while the last answer is still on screen: say so, and dim what is now out of date
              <p className="loading-line" role="status" data-testid="loading-line">
                <span className="spinner spinner--inline" aria-hidden="true" />
                Looking up{question ? `: ${question}` : "..."}
              </p>
            ) : null}
            {phase === "error" ? (
              <ErrorState error={error} onRetry={() => retry.current?.()} onHome={goHome} />
            ) : null}
            {answer && phase !== "error" ? (
              <div className={phase === "loading" ? "result-stale" : undefined} aria-busy={phase === "loading" || undefined}>
                <Result
                  answer={answer}
                  suggestions={suggestions?.suggestions ?? []}
                  busy={phase === "loading"}
                  refreshing={refreshing}
                  onAsk={runQuestion}
                  onPage={onPage}
                  pageSize={pageSize}
                  onPageSize={onPageSize}
                  onExpand={onExpand}
                />
                {/* keyed: "copied" belongs to one link, and a new answer's link has not been copied */}
                <ShareLine key={answer.slug} slug={answer.slug} />
              </div>
            ) : null}
          </>
        )}
      </main>

      <footer className="footer">
        <span>OWCS NA, EMEA, Korea and China, plus the Asia and international events, 2024-2026. Player stats are NA and EMEA only. Every row links to its source.</span>
        <span>
          Data from the{" "}
          <a href="https://developers.faceit.com" target="_blank" rel="noreferrer noopener">
            FACEIT Data API
          </a>{" "}
          and{" "}
          <a href="https://liquipedia.net/overwatch/" target="_blank" rel="noreferrer noopener">
            Liquipedia
          </a>{" "}
          (
          <a href="https://creativecommons.org/licenses/by-sa/3.0/" target="_blank" rel="noreferrer noopener license">
            CC-BY-SA 3.0
          </a>
          ). Not affiliated with FACEIT, Liquipedia or Blizzard Entertainment.
        </span>
        <span data-testid="privacy">
          Questions are logged as text, to improve the answers: no account, cookie or IP address is stored with them
          (an IP address is held in memory for a few minutes to limit request rates). A shared link is public: anyone
          with it can see the question. Page views are counted anonymously, without cookies.
        </span>
      </footer>
    </div>
  );
}

function ShareLine({ slug }) {
  const [copied, setCopied] = useState(false);
  if (!slug) return null;
  const url = `${window.location.origin}/q/${slug}`;
  return (
    <p className="share" data-testid="share">
      <span className="share-url">{url}</span>
      <button
        type="button"
        className="chip"
        onClick={async () => {
          try {
            await navigator.clipboard?.writeText(url);
            setCopied(true);
          } catch {
            setCopied(false); // no clipboard permission: the URL is on screen to copy by hand
          }
        }}
      >
        {copied ? "copied" : "copy link"}
      </button>
      <span className="muted">re-runs against current data</span>
    </p>
  );
}
