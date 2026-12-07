import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

// Race preview: an LLM explains the model's top picks, and every claim is
// fact-checked against the data on the backend before it gets here (see
// backend/app/llm/validate.py). Only verified claims are shown, each with
// the data it rests on. Hidden entirely when the backend has the feature
// off (production, for now — it runs on a local model).
const STATUS_LABELS = {
  verified: "Verified",
  partial: "Partially verified",
};

export default function RacePreview({ request, user }) {
  const [enabled, setEnabled] = useState(false);
  // The preview is tied to the request it was made for, so a new simulation
  // (a new `request`) shows a fresh panel without an effect to reset it.
  const [run, setRun] = useState({ request: null, preview: null, error: "", loading: false });

  useEffect(() => {
    api
      .previewAvailable()
      .then((data) => setEnabled(Boolean(data?.enabled)))
      .catch(() => setEnabled(false));
  }, []);

  if (!enabled || !request) return null;

  const isPaid = user?.tier === "paid";
  const { preview, error, loading } = run.request === request ? run : { preview: null, error: "", loading: false };

  async function handleGenerate() {
    const forRequest = request;
    setRun({ request: forRequest, preview: null, error: "", loading: true });
    const update = (fields) => setRun((current) => (current.request === forRequest ? { ...current, ...fields } : current));
    try {
      update({ preview: await api.generatePreview(forRequest), loading: false });
    } catch (err) {
      update({ error: err.message, loading: false });
    }
  }

  return (
    <section className="race-preview">
      <div className="section-heading">
        <p className="eyebrow">Race Preview</p>
        <h2>What the data says about the model's picks</h2>
        <p>Every claim below is checked against the data before it's shown. The reasons are facts about each horse, not a breakdown of how the model weighs them.</p>
      </div>

      {!isPaid ? (
        <p className="race-preview-note">
          Race previews are available on the paid plan.{" "}
          {user ? <Link to="/account">Upgrade</Link> : <Link to="/login">Log in</Link>}
        </p>
      ) : (
        <>
          <button type="button" className="run-button" onClick={handleGenerate} disabled={loading}>
            {loading ? "Generating preview..." : "Generate race preview"}
          </button>
          {loading && (
            <p className="race-preview-note">This can take up to a minute while the local model works.</p>
          )}
          {error && <p className="race-preview-error">{error}</p>}
          {preview && <PreviewBody preview={preview} />}
        </>
      )}
    </section>
  );
}

function PreviewBody({ preview }) {
  if (preview.status === "unavailable") {
    return <p className="race-preview-note">{preview.message}</p>;
  }
  return (
    <div className="race-preview-body">
      <p className={`race-preview-status race-preview-status--${preview.status}`}>
        {STATUS_LABELS[preview.status] ?? preview.status}
      </p>
      {preview.status === "partial" && (
        <p className="race-preview-note">Claims that couldn't be checked were removed.</p>
      )}
      {preview.picks.map((pick) => (
        <article className="race-preview-pick" key={pick.horse}>
          <h3>
            <span className="race-card-badge">{pick.modelRank}</span>
            {pick.horse}
          </h3>
          <ul>
            {pick.reasons.map((reason, index) => (
              <li key={`${reason.field}-${index}`}>
                <span>{reason.claim}</span>
                <span className="race-preview-evidence">{reason.evidence}</span>
              </li>
            ))}
          </ul>
        </article>
      ))}
      <p className="race-preview-summary">{preview.summary}</p>
    </div>
  );
}
