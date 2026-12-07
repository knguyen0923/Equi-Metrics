// Session restore on page load: a stale token is cleared quietly (no
// redirect), but a server hiccup must not log the user out.
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "./AuthContext";
import { useAuth } from "./useAuth";
import { api, getToken, setToken } from "../lib/api";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal();
  return { ...actual, api: { ...actual.api, me: vi.fn(), login: vi.fn() } };
});

function Probe() {
  const { user, loading, refreshUser } = useAuth();
  if (loading) return <p>loading</p>;
  return (
    <>
      <p>{user ? `user:${user.email}:${user.tier}` : "anonymous"}</p>
      <button onClick={() => refreshUser()}>refresh</button>
    </>
  );
}

function renderProvider() {
  return render(
    <AuthProvider>
      <Probe />
    </AuthProvider>
  );
}

function statusError(status, message = "x") {
  const err = new Error(message);
  err.status = status;
  return err;
}

describe("AuthProvider session restore", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });
  afterEach(() => localStorage.clear());

  it("restores the user from a valid stored token", async () => {
    setToken("good");
    api.me.mockResolvedValue({ email: "a@b.co", tier: "free" });
    renderProvider();
    expect(await screen.findByText("user:a@b.co:free")).toBeInTheDocument();
  });

  it("clears a stale token quietly on a 401", async () => {
    setToken("stale");
    api.me.mockRejectedValue(statusError(401));
    renderProvider();
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
    expect(getToken()).toBeNull();
  });

  it("keeps the token when the server is unreachable or erroring", async () => {
    setToken("good");
    api.me.mockRejectedValue(new Error("Couldn't reach the server."));
    renderProvider();
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
    expect(getToken()).toBe("good");
  });

  it("keeps the token on a 5xx too", async () => {
    setToken("good");
    api.me.mockRejectedValue(statusError(502));
    renderProvider();
    await screen.findByText("anonymous");
    expect(getToken()).toBe("good");
  });

  it("refreshUser re-fetches the user (e.g. after Stripe checkout)", async () => {
    setToken("good");
    api.me.mockResolvedValueOnce({ email: "a@b.co", tier: "free" }).mockResolvedValueOnce({ email: "a@b.co", tier: "paid" });
    renderProvider();
    await screen.findByText("user:a@b.co:free");
    screen.getByText("refresh").click();
    await waitFor(() => expect(screen.getByText("user:a@b.co:paid")).toBeInTheDocument());
  });
});
