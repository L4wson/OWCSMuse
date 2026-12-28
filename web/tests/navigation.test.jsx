/** The address bar, the Back button and "Try again" (audit findings 4, 14 and 15). */
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App from "../src/App.jsx";
import { LEADERBOARD, SUGGESTIONS, VERSUS, fail, mockFetch, ok } from "./fixtures.js";

function mount(routes) {
  const fetchMock = mockFetch([["/suggestions", ok(SUGGESTIONS)], ...routes]);
  vi.stubGlobal("fetch", fetchMock);
  return { ...render(<App />), fetchMock };
}

const back = (path) =>
  act(async () => {
    window.history.replaceState({}, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });

const calls = (fetchMock, part) => fetchMock.calls.filter((call) => call.url.includes(part)).length;

beforeEach(() => window.history.replaceState({}, "", "/"));

describe("Back", () => {
  it("to the start shows the landing page, not the answer that was left", async () => {
    mount([["/ask", ok(VERSUS)]]);
    await userEvent.type(await screen.findByRole("textbox"), "Sugarfree map record against Zeruhh{Enter}");
    await waitFor(() => expect(window.location.pathname).toBe(`/q/${VERSUS.slug}`));
    await back("/");
    expect(screen.queryByTestId("answer")).not.toBeInTheDocument();
    expect(await screen.findByTestId("suggestions")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("");
  });

  it("while a question is loading drops it: its answer does not pull the reader away again", async () => {
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    window.history.replaceState({}, "", `/q/${VERSUS.slug}`);
    mount([[`/query/${VERSUS.slug}`, ok(VERSUS)], ["/ask", async () => { await gate; return ok(LEADERBOARD); }]]);
    await screen.findByTestId("answer");
    const box = screen.getByRole("textbox");
    await userEvent.clear(box);
    await userEvent.type(box, "who had the most eliminations{Enter}");
    await back("/");
    await act(async () => release());
    expect(window.location.pathname).toBe("/");
    expect(screen.queryByTestId("answer")).not.toBeInTheDocument();
  });
});

describe("Try again", () => {
  it("on a shared link asks for the link again", async () => {
    window.history.replaceState({}, "", `/q/${VERSUS.slug}`);
    let busy = true;
    const { fetchMock } = mount([[`/query/${VERSUS.slug}`, () => (busy ? fail(503) : ok(VERSUS))]]);
    const again = await screen.findByRole("button", { name: "Try again" });
    busy = false;
    await userEvent.click(again);
    expect(await screen.findByTestId("answer")).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/q/${VERSUS.slug}`);
    expect(calls(fetchMock, "/query/")).toBe(2);
  });

  it("after Back to a link that failed asks for that link, not for the question left behind", async () => {
    let busy = true;
    const { fetchMock } = mount([
      ["/ask", ok(LEADERBOARD)],
      [`/query/${VERSUS.slug}`, () => (busy ? fail(503) : ok(VERSUS))],
    ]);
    await userEvent.type(await screen.findByRole("textbox"), "who had the most eliminations{Enter}");
    await screen.findByTestId("answer");
    await back(`/q/${VERSUS.slug}`);
    const again = await screen.findByRole("button", { name: "Try again" });
    busy = false;
    await userEvent.click(again);
    expect(await screen.findByTestId("answer-sentence")).toHaveTextContent("sug2rfree is 22-20 in maps");
    expect(calls(fetchMock, "/ask")).toBe(1);
  });

  it("on a question asks it again and takes its address", async () => {
    let busy = true;
    mount([["/ask", () => (busy ? fail(503) : ok(VERSUS))]]);
    await userEvent.type(await screen.findByRole("textbox"), "Sugarfree map record against Zeruhh{Enter}");
    const again = await screen.findByRole("button", { name: "Try again" });
    busy = false;
    await userEvent.click(again);
    await waitFor(() => expect(window.location.pathname).toBe(`/q/${VERSUS.slug}`));
  });
});

describe("an answer without a link", () => {
  it("is shown, offers no link, and does not keep the address of the question before it", async () => {
    window.history.replaceState({}, "", `/q/${VERSUS.slug}`);
    mount([[`/query/${VERSUS.slug}`, ok(VERSUS)], ["/ask", ok({ ...LEADERBOARD, slug: null, url: null })]]);
    await screen.findByTestId("answer");
    const box = screen.getByRole("textbox");
    await userEvent.clear(box);
    await userEvent.type(box, "who had the most eliminations{Enter}");
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    expect(screen.getByTestId("answer")).toBeInTheDocument();
    expect(screen.queryByTestId("share")).not.toBeInTheDocument();
  });
});
