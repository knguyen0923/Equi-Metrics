// The debounced horse search: stale responses must not overwrite newer
// ones, and clearing the term clears the results.
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDebouncedSearch } from "./useDebouncedSearch";

describe("useDebouncedSearch", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("ignores a slow response for an older term", async () => {
    const pending = {};
    const fetchFn = vi.fn((term) => new Promise((resolve) => (pending[term] = resolve)));
    const { result, rerender } = renderHook(({ term }) => useDebouncedSearch(term, term.length > 0, fetchFn), {
      initialProps: { term: "ab" },
    });
    await act(async () => vi.advanceTimersByTime(300));
    rerender({ term: "abc" });
    await act(async () => vi.advanceTimersByTime(300));

    await act(async () => pending.abc(["new"]));
    await act(async () => pending.ab(["old"]));
    expect(result.current[0]).toEqual(["new"]);
  });

  it("clears the results when the search is cleared", async () => {
    const fetchFn = vi.fn().mockResolvedValue(["match"]);
    const { result, rerender } = renderHook(({ term }) => useDebouncedSearch(term, term.length > 0, fetchFn), {
      initialProps: { term: "ab" },
    });
    await act(async () => vi.advanceTimersByTime(300));
    expect(result.current[0]).toEqual(["match"]);
    rerender({ term: "" });
    expect(result.current[0]).toEqual([]);
  });
});
