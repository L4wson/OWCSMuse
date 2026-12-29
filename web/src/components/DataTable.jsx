import { Fragment } from "react";

import { formatCell } from "../format.js";

// A row's identity. `match_id` alone is not one: map-grain evidence has a row per map, so a
// match repeats. Duplicate keys make React keep rows of the previous answer on screen, so the
// key is every field that distinguishes a row at any grain, plus its position as the last word.
const rowKey = (row, index) =>
  [row.entity?.id, row.match_id, row.round_number, row.team, index].map((part) => part ?? "").join("|");

/**
 * One table for every shape the API returns.
 *
 * Columns arrive described - key, label and type - so a map-grain answer shows
 * maps and a series-grain answer shows series without this component knowing
 * which was asked, and a new column renders correctly the day it appears. Each
 * cell carries its label, which is what turns the table into cards on a narrow
 * screen (see styles.css): one DOM, two layouts.
 *
 * `rankedBy` names the column a ranking is ordered by. It gets the row a rank and
 * makes that number stand out, and on a phone it is what a closed card shows:
 * rank, name, number, with the rest a tap away.
 */
export default function DataTable({
  rows,
  columns = [],
  caption,
  expandedId = null,
  onExpand = null,
  expandLabel = "See maps",
  rankedBy = null,
  className = "",
  emptyText = "No rows.",
}) {
  if (!rows?.length || !columns.length) return <p className="muted">{emptyText}</p>;

  const ranked = rows.length > 1 && columns.some((column) => column.key === rankedBy);
  const ranks = ranked ? ranksOf(rows, rankedBy) : [];
  const [nameColumn] = columns;

  return (
    <div className={`table-wrap ${className}`}>
      <table className={ranked ? "data data--ranked" : "data"}>
        {caption ? <caption>{caption}</caption> : null}
        <thead>
          <tr>
            {onExpand ? <th scope="col">Evidence</th> : null}
            {ranked ? <th scope="col">Rank</th> : null}
            {columns.map((column) => (
              <th key={column.key} scope="col" className={ranked && column.key === rankedBy ? "primary" : undefined}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => {
            const entity = row.entity ?? null;
            const isExpanded = entity?.id != null && expandedId != null && String(entity.id) === String(expandedId);
            return (
              <tr
                key={rowKey(row, index)}
                className={isExpanded ? "row row--expanded" : "row"}
                aria-current={isExpanded ? "true" : undefined}
              >
                {onExpand ? (
                  <td data-label="Evidence" className="cell-expand">
                    <button
                      type="button"
                      className={isExpanded ? "expand expand--on" : "expand"}
                      aria-pressed={isExpanded ? "true" : "false"}
                      disabled={!entity?.id}
                      onClick={() => onExpand(entity.id, row)}
                    >
                      {isExpanded ? "Showing" : expandLabel}
                      <span className="visually-hidden"> for {entity?.name ?? "this row"}</span>
                    </button>
                  </td>
                ) : null}
                {ranked ? (
                  <td data-label="Rank" className="cell cell-rank">
                    {ranks[index]}
                  </td>
                ) : null}
                {columns.map((column) => (
                  <td key={column.key} data-label={column.label} className={cellClass(column, ranked, rankedBy, nameColumn)}>
                    <Cell row={row} column={column} />
                    {ranked && column === nameColumn ? (
                      // opens the card on a phone, by CSS alone; a wide table shows every column and hides this
                      <details className="row-more">
                        <summary aria-label={`More about ${formatCell(row, column)}`} />
                      </details>
                    ) : null}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function cellClass(column, ranked, rankedBy, nameColumn) {
  const base = `cell cell--${column.type}`;
  if (!ranked) return base;
  if (column === nameColumn) return `${base} cell-name`;
  return column.key === rankedBy ? `${base} primary` : base;
}

/** 1, 2, 2, 4: rows with the same number share a rank, however the service broke the tie. */
function ranksOf(rows, key) {
  const ranks = [];
  rows.forEach((row, index) => {
    ranks.push(index && row[key] === rows[index - 1][key] ? ranks[index - 1] : index + 1);
  });
  return ranks;
}

/** A wiki path is one long word to a browser: let it wrap after a slash rather than in the middle of a name. */
function breakable(text) {
  const parts = String(text).split("/");
  if (parts.length < 3) return text;
  return parts.map((part, index) => (
    <Fragment key={index}>
      {index ? (
        <>
          /<wbr />
        </>
      ) : null}
      {part}
    </Fragment>
  ));
}

function Cell({ row, column }) {
  const raw = row[column.key];

  if (column.type === "link" && raw) {
    // The row says where it came from: a FACEIT room, or a Liquipedia page for a series only Liquipedia holds.
    const label = /liquipedia\.net/.test(String(raw)) ? "Liquipedia" : "FACEIT";
    return (
      <a href={raw} target="_blank" rel="noreferrer noopener" className="source-link">
        {label}
      </a>
    );
  }
  if (column.type === "result" && raw) {
    return <span className={`result result--${String(raw)}`}>{raw}</span>;
  }
  if (column.type === "flag") {
    return raw === false ? (
      <span className="flag flag--missing" title="FACEIT recorded no per-map stats for this series">
        none
      </span>
    ) : (
      <span className="flag">yes</span>
    );
  }
  return <>{breakable(formatCell(row, column))}</>;
}
