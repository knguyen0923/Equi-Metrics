// Account is gated on auth (see the component's own comment) and its only
// real behavior is the change-password form — both are covered here. The
// backend (api.js) and auth context are both mocked.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Account from "./Account";
import { api } from "../lib/api";
import { useAuth } from "../context/useAuth";

vi.mock("../lib/api", () => ({
  api: {
    changePassword: vi.fn(),
    createCheckoutSession: vi.fn(),
    createPortalSession: vi.fn(),
  },
}));

vi.mock("../context/useAuth", () => ({
  useAuth: vi.fn(),
}));

function renderAccount() {
  return render(
    <MemoryRouter initialEntries={["/account"]}>
      <Routes>
        <Route path="/account" element={<Account />} />
        <Route path="/login" element={<p>Login page</p>} />
      </Routes>
    </MemoryRouter>
  );
}

describe("Account", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders nothing while the session is still being restored", () => {
    useAuth.mockReturnValue({ user: null, loading: true });
    const { container } = renderAccount();
    expect(container).toBeEmptyDOMElement();
  });

  it("redirects to /login once loading finishes and there's no logged-in user", async () => {
    useAuth.mockReturnValue({ user: null, loading: false });
    renderAccount();
    expect(await screen.findByText("Login page")).toBeInTheDocument();
  });

  it("shows the logged-in user's email", () => {
    useAuth.mockReturnValue({ user: { email: "rider@example.com" }, loading: false });
    const { container } = renderAccount();
    // Scoped to the page heading, not the Navbar — which also shows the
    // logged-in user's email as its account link, so an unscoped query
    // would match twice.
    const heading = within(container.querySelector(".section-heading"));
    expect(heading.getByText("rider@example.com")).toBeInTheDocument();
  });

  it("submitting valid passwords calls changePassword, signs back in with the new password, and shows a success message", async () => {
    const user = userEvent.setup();
    const login = vi.fn().mockResolvedValue(undefined);
    useAuth.mockReturnValue({ user: { email: "rider@example.com" }, loading: false, login });
    api.changePassword.mockResolvedValue(null);
    renderAccount();

    await user.type(screen.getByLabelText("Current password"), "old-password-123");
    await user.type(screen.getByLabelText("New password"), "brand-new-password");
    await user.click(screen.getByRole("button", { name: "Change Password" }));

    expect(api.changePassword).toHaveBeenCalledWith("old-password-123", "brand-new-password");
    expect(await screen.findByText("Password updated.")).toBeInTheDocument();
    // The change invalidates the old token (token_version bump), so the page
    // signs back in with the new password to get a fresh one.
    expect(login).toHaveBeenCalledWith("rider@example.com", "brand-new-password");
    // Fields are cleared after a successful change (see handleSubmit).
    expect(screen.getByLabelText("Current password")).toHaveValue("");
    expect(screen.getByLabelText("New password")).toHaveValue("");
  });

  it("shows the API's error message if the current password is wrong", async () => {
    const user = userEvent.setup();
    useAuth.mockReturnValue({ user: { email: "rider@example.com" }, loading: false });
    api.changePassword.mockRejectedValue(new Error("Current password is incorrect"));
    renderAccount();

    await user.type(screen.getByLabelText("Current password"), "wrong-password");
    await user.type(screen.getByLabelText("New password"), "brand-new-password");
    await user.click(screen.getByRole("button", { name: "Change Password" }));

    expect(await screen.findByText("Current password is incorrect")).toBeInTheDocument();
    expect(screen.queryByText("Password updated.")).not.toBeInTheDocument();
  });

  it("logs out with a note if signing back in after a password change fails", async () => {
    const user = userEvent.setup();
    const login = vi.fn().mockRejectedValue(new Error("Couldn't reach the server."));
    const logout = vi.fn();
    useAuth.mockReturnValue({ user: { email: "rider@example.com" }, loading: false, login, logout });
    api.changePassword.mockResolvedValue(null);
    renderAccount();

    await user.type(screen.getByLabelText("Current password"), "old-password-123");
    await user.type(screen.getByLabelText("New password"), "brand-new-password");
    await user.click(screen.getByRole("button", { name: "Change Password" }));

    await waitFor(() => expect(logout).toHaveBeenCalled());
  });

  it("password inputs have autocomplete hints for password managers", () => {
    useAuth.mockReturnValue({ user: { email: "rider@example.com" }, loading: false });
    renderAccount();
    expect(screen.getByLabelText("Current password")).toHaveAttribute("autocomplete", "current-password");
    expect(screen.getByLabelText("New password")).toHaveAttribute("autocomplete", "new-password");
  });

  describe("subscription section", () => {
    // jsdom's window.location.href isn't spy-able in place (its property
    // descriptor isn't configurable), so the whole location object is
    // swapped out for a plain stub for the duration of each test here —
    // same pattern as lib/api.test.js's 401-redirect test.
    let originalLocation;

    beforeEach(() => {
      originalLocation = window.location;
      delete window.location;
      window.location = { ...originalLocation, href: "" };
    });

    afterEach(() => {
      window.location = originalLocation;
    });

    it("shows Free plan and an Upgrade button for a free-tier user, and redirects to Checkout", async () => {
      const user = userEvent.setup();
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "free" }, loading: false });
      api.createCheckoutSession.mockResolvedValue({ checkout_url: "https://checkout.stripe.com/abc" });
      renderAccount();

      expect(screen.getByText("Free")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Upgrade" }));

      expect(api.createCheckoutSession).toHaveBeenCalled();
      await waitFor(() => expect(window.location.href).toBe("https://checkout.stripe.com/abc"));
    });

    it("shows Pro plan and a Manage Subscription button for a paid-tier user, and redirects to the Portal", async () => {
      const user = userEvent.setup();
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "paid" }, loading: false });
      api.createPortalSession.mockResolvedValue({ portal_url: "https://billing.stripe.com/abc" });
      renderAccount();

      expect(screen.getByText("Pro")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Manage Subscription" }));

      expect(api.createPortalSession).toHaveBeenCalled();
      await waitFor(() => expect(window.location.href).toBe("https://billing.stripe.com/abc"));
    });

    it("shows the renewal date for a paid-tier user with a current_period_end", () => {
      useAuth.mockReturnValue({
        user: { email: "rider@example.com", tier: "paid", current_period_end: "2026-08-30T00:41:49" },
        loading: false,
      });
      renderAccount();

      expect(screen.getByText("Renews August 30, 2026")).toBeInTheDocument();
    });

    it("does not show a renewal date for a free-tier user", () => {
      useAuth.mockReturnValue({
        user: { email: "rider@example.com", tier: "free", current_period_end: null },
        loading: false,
      });
      renderAccount();

      expect(screen.queryByText(/^Renews/)).not.toBeInTheDocument();
    });

    it("shows an error message if starting checkout fails", async () => {
      const user = userEvent.setup();
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "free" }, loading: false });
      api.createCheckoutSession.mockRejectedValue(new Error("Billing is not configured on this server"));
      renderAccount();

      await user.click(screen.getByRole("button", { name: "Upgrade" }));

      expect(await screen.findByText("Billing is not configured on this server")).toBeInTheDocument();
    });

    it("tells a free-tier user what Pro unlocks today, and lists the roadmap models", () => {
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "free" }, loading: false });
      renderAccount();

      expect(screen.getByText(/Pro unlocks fact-checked race previews/)).toBeInTheDocument();
      expect(screen.getByText("Coming soon to Pro")).toBeInTheDocument();
      expect(screen.getByText("Random Forest")).toBeInTheDocument();
      expect(screen.getByText("LightGBM Ranker")).toBeInTheDocument();
      expect(screen.getByText("CatBoost Ranker")).toBeInTheDocument();
      expect(screen.getByText("Neural Network Ranker")).toBeInTheDocument();
    });

    it("tells a paid-tier user what their subscription includes", () => {
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "paid" }, loading: false });
      renderAccount();

      expect(screen.getByText(/Your subscription is real .* includes fact-checked race previews/)).toBeInTheDocument();
      expect(screen.getByText("Coming soon to Pro")).toBeInTheDocument();
    });

    it("sends a user whose payment failed to the portal, not to a second checkout", async () => {
      const user = userEvent.setup();
      useAuth.mockReturnValue({
        user: { email: "rider@example.com", tier: "free", subscription_status: "past_due" },
        loading: false,
      });
      api.createPortalSession.mockResolvedValue({ portal_url: "https://billing.stripe.com/portal/abc" });
      renderAccount();
      await user.click(screen.getByRole("button", { name: "Manage Subscription" }));
      expect(api.createPortalSession).toHaveBeenCalled();
      expect(api.createCheckoutSession).not.toHaveBeenCalled();
    });

    it("re-reads the plan from the server after returning from Checkout", async () => {
      const refreshUser = vi.fn().mockResolvedValue({ email: "rider@example.com", tier: "paid" });
      useAuth.mockReturnValue({ user: { email: "rider@example.com", tier: "free" }, loading: false, refreshUser });
      render(
        <MemoryRouter initialEntries={["/account?checkout=success"]}>
          <Routes>
            <Route path="/account" element={<Account />} />
          </Routes>
        </MemoryRouter>
      );
      await waitFor(() => expect(refreshUser).toHaveBeenCalled());
    });
  });
});
