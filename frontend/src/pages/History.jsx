import { useEffect, useRef, useState } from "react";
import Navbar from "../components/Navbar";
import Results from "./Results";
import { useAuth } from "../context/useAuth";
import { api } from "../lib/api";

const PAGE_SIZE = 20;

export default function History() {
  const { user, loading } = useAuth();
  const [simulations, setSimulations] = useState([]);
  const [error, setError] = useState("");
  const [listLoading, setListLoading] = useState(true);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);

  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  // Tracks which row's detail request is the most recent one, so a slower
  // older request resolving after a newer one can't overwrite it (or clear
  // a loading state that belongs to the still-in-flight newer request).
  const latestRequestedId = useRef(null);

  // Only fetches once we know who the user is (or that there isn't one).
  // Re-runs if `user` changes, e.g. after logging in while already on this page.
  useEffect(() => {
    if (!user) return;
    let ignore = false;
    api
      .getHistory({ skip: 0, limit: PAGE_SIZE })
      .then((page) => {
        if (ignore) return;
        setSimulations(page);
        setHasMore(page.length === PAGE_SIZE);
      })
      .catch((err) => !ignore && setError(err.message))
      .finally(() => !ignore && setListLoading(false));
    return () => {
      ignore = true;
    };
  }, [user]);

  function loadMore() {
    setError("");
    setLoadingMore(true);
    api
      .getHistory({ skip: simulations.length, limit: PAGE_SIZE })
      .then((page) => {
        // A run saved in another tab shifts the pages by one; skip repeats.
        setSimulations((prev) => {
          const seen = new Set(prev.map((s) => s.id));
          return [...prev, ...page.filter((s) => !seen.has(s.id))];
        });
        setHasMore(page.length === PAGE_SIZE);
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoadingMore(false));
  }

  function handleRowClick(sim) {
    // Clicking the already-open row collapses it instead of re-fetching.
    if (selectedId === sim.id) {
      setSelectedId(null);
      setDetail(null);
      latestRequestedId.current = null;
      return;
    }
    setSelectedId(sim.id);
    setDetail(null);
    setDetailError("");
    setDetailLoading(true);
    latestRequestedId.current = sim.id;
    api
      .getHistoryDetail(sim.id)
      .then((data) => {
        if (latestRequestedId.current !== sim.id) return; // a newer row was clicked meanwhile
        setDetail(data);
      })
      .catch((err) => {
        if (latestRequestedId.current !== sim.id) return;
        setDetailError(err.message);
      })
      .finally(() => {
        if (latestRequestedId.current !== sim.id) return;
        setDetailLoading(false);
      });
  }

  return (
    <>
      <Navbar />
      <main className="page">
        <section className="setup-card" style={{ marginTop: '40px' }}>
          <div className="section-heading">
            <h2>Simulation History</h2>
            <p>Review your previously run prediction models. Click a row for the full ranking breakdown.</p>
          </div>

          {/* loading: still checking for a saved session, don't flash a "log in" prompt first */}
          {loading ? (
            <p style={{ color: 'var(--text-muted)' }}>Loading…</p>
          ) : !user ? (
            <div style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)', border: '1px dashed var(--border)', borderRadius: 'var(--radius-md)' }}>
              <p>Log in to view your simulation history.</p>
            </div>
          ) : error && simulations.length === 0 ? (
            <p role="alert" style={{ color: 'var(--orange)' }}>{error}</p>
          ) : listLoading ? (
            <p role="status" style={{ color: 'var(--text-muted)' }}>Loading your simulations…</p>
          ) : simulations.length === 0 ? (
            <div style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)', border: '1px dashed var(--border)', borderRadius: 'var(--radius-md)' }}>
              <p>No simulations yet — run one from the Home page while logged in.</p>
            </div>
          ) : (
            <div className="model-table-card">
              <table>
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Track</th>
                    <th>Model Used</th>
                    <th>Predicted Winner</th>
                  </tr>
                </thead>
                <tbody>
                  {simulations.map((sim) => (
                    <tr
                      key={sim.id}
                      onClick={() => handleRowClick(sim)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          handleRowClick(sim);
                        }
                      }}
                      tabIndex={0}
                      aria-expanded={selectedId === sim.id}
                      style={{
                        cursor: "pointer",
                        backgroundColor: selectedId === sim.id ? 'var(--bg-card-soft)' : 'transparent',
                      }}
                    >
                      <td>{sim.date}</td>
                      <td>{sim.track}</td>
                      <td>{sim.model}</td>
                      <td style={{ color: 'var(--orange-light)' }}>{sim.winner}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {error && <p role="alert" style={{ color: 'var(--orange)', padding: '0 16px' }}>{error}</p>}
              {hasMore && (
                <div style={{ textAlign: 'center', padding: '12px' }}>
                  <button type="button" className="primary-button" onClick={loadMore} disabled={loadingMore}>
                    {loadingMore ? "Loading…" : "Load more"}
                  </button>
                </div>
              )}
            </div>
          )}

          {selectedId && (
            <div style={{ marginTop: "16px" }}>
              {detailLoading && <p style={{ color: 'var(--text-muted)' }}>Loading breakdown...</p>}
              {detailError && <p style={{ color: 'var(--orange)' }}>{detailError}</p>}
              {detail && (
                <>
                  <p style={{ color: 'var(--text-muted)' }}>
                    {detail.track} — {detail.date} — {detail.model}
                  </p>
                  <Results data={detail.results} />
                </>
              )}
            </div>
          )}
        </section>
      </main>
    </>
  );
}
