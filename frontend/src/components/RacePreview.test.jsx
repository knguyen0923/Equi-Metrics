// Covers the race preview panel's states: hidden when the feature is off,
// an upgrade note for free/anonymous users, and the paid flow (button ->
// verified/partial/unavailable preview). The API is mocked; the backend's
// own checks live in backend/tests/test_preview_router.py.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RacePreview from "./RacePreview";
import { api } from "../lib/api";

vi.mock("../lib/api", () => ({
  api: {
    previewAvailable: vi.fn(),
    generatePreview: vi.fn(),
  },
}));

const REQUEST = {
  course: "Ascot",
  going: "Good",
  race_class: "Class 1",
  region: "GB",
  surface: "Turf",
  distance_category: "Mile",
  profile_ids: [1, 2, 3, 4, 5],
};

const PAID = { email: "rider@example.com", tier: "paid" };
const FREE = { email: "rider@example.com", tier: "free" };

const VERIFIED = {
  status: "verified",
  message: null,
  summary: "The model ranks Coton Star (FR) first (51%), Kasymir (FR) second (25%) and Invincible Guard (FR) third (17%).",
  picks: [
    {
      horse: "Coton Star (FR)",
      modelRank: 1,
      reasons: [
        { claim: "Highest Elo in the field.", field: "horse_elo_before", evidence: "Elo 1,642 · highest in field" },
        { claim: "Its chance according to the model.", field: "win_probability", evidence: "Model win chance 51%" },
      ],
    },
    {
      horse: "Kasymir (FR)",
      modelRank: 2,
      reasons: [{ claim: "Its jockey wins often.", field: "jockey_win_rate", evidence: "Jockey win rate 18.5%" }],
    },
  ],
};

function renderPanel(props) {
  return render(
    <MemoryRouter>
      <RacePreview request={REQUEST} user={PAID} {...props} />
    </MemoryRouter>
  );
}

describe("RacePreview", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.previewAvailable.mockResolvedValue({ enabled: true });
  });

  it("renders nothing when previews are turned off", async () => {
    api.previewAvailable.mockResolvedValue({ enabled: false });
    const { container } = renderPanel();
    await waitFor(() => expect(api.previewAvailable).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing before a simulation has run", async () => {
    const { container } = renderPanel({ request: null });
    await waitFor(() => expect(api.previewAvailable).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("shows free users an upgrade note instead of the button", async () => {
    renderPanel({ user: FREE });
    expect(await screen.findByText(/available on the paid plan/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /upgrade/i })).toHaveAttribute("href", "/account");
    expect(screen.queryByRole("button", { name: /generate race preview/i })).not.toBeInTheDocument();
  });

  it("shows logged-out users the paid-plan note with a log-in link", async () => {
    renderPanel({ user: null });
    expect(await screen.findByText(/available on the paid plan/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /log in/i })).toHaveAttribute("href", "/login");
  });

  it("generates a verified preview showing each claim with its evidence", async () => {
    api.generatePreview.mockResolvedValue(VERIFIED);
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole("button", { name: /generate race preview/i }));

    expect(api.generatePreview).toHaveBeenCalledWith(REQUEST);
    expect(await screen.findByText("Verified")).toBeInTheDocument();
    expect(screen.getByText("Coton Star (FR)")).toBeInTheDocument();
    expect(screen.getByText("Highest Elo in the field.")).toBeInTheDocument();
    expect(screen.getByText("Elo 1,642 · highest in field")).toBeInTheDocument();
    expect(screen.getByText("Jockey win rate 18.5%")).toBeInTheDocument();
    expect(screen.getByText(VERIFIED.summary)).toBeInTheDocument();
  });

  it("labels a partially verified preview", async () => {
    api.generatePreview.mockResolvedValue({ ...VERIFIED, status: "partial" });
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole("button", { name: /generate race preview/i }));

    expect(await screen.findByText("Partially verified")).toBeInTheDocument();
    expect(screen.getByText(/claims that couldn't be checked were removed/i)).toBeInTheDocument();
  });

  it("shows the message when no verified preview could be made", async () => {
    api.generatePreview.mockResolvedValue({
      status: "unavailable",
      picks: [],
      summary: "The model ranks A first (50%), B second (30%) and C third (20%).",
      message: "We couldn't produce a verified preview for this race.",
    });
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole("button", { name: /generate race preview/i }));

    expect(await screen.findByText(/couldn't produce a verified preview/i)).toBeInTheDocument();
  });

  it("shows API errors", async () => {
    api.generatePreview.mockRejectedValue(new Error("Rate limit exceeded: 5 per 1 minute"));
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole("button", { name: /generate race preview/i }));

    expect(await screen.findByText("Rate limit exceeded: 5 per 1 minute")).toBeInTheDocument();
  });

  it("clears the preview when a new simulation runs", async () => {
    api.generatePreview.mockResolvedValue(VERIFIED);
    const user = userEvent.setup();
    const { rerender } = renderPanel();
    await user.click(await screen.findByRole("button", { name: /generate race preview/i }));
    await screen.findByText("Verified");

    rerender(
      <MemoryRouter>
        <RacePreview request={{ ...REQUEST, going: "Firm" }} user={PAID} />
      </MemoryRouter>
    );

    expect(screen.queryByText("Verified")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /generate race preview/i })).toBeInTheDocument();
  });
});
