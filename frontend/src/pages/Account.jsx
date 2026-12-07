import { useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import Navbar from "../components/Navbar";
import { useAuth } from "../context/useAuth";
import { api } from "../lib/api";

// Minimal account page — change-password plus subscription management.
// Only reachable when logged in; bounces to /login otherwise.
export default function Account() {
  const { user, loading, login, logout, refreshUser } = useAuth();
  const [searchParams] = useSearchParams();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [billingError, setBillingError] = useState("");
  const [billingSubmitting, setBillingSubmitting] = useState(false);
  const checkoutResult = searchParams.get("checkout");

  // Back from Stripe Checkout: the webhook that changes the tier may land
  // a moment after the redirect, so re-read the user now and once more
  // shortly after, instead of showing "Free" next to "Thanks!".
  useEffect(() => {
    if (checkoutResult !== "success" || !refreshUser) return;
    refreshUser().catch(() => {});
    const timer = setTimeout(() => refreshUser().catch(() => {}), 3000);
    return () => clearTimeout(timer);
  }, [checkoutResult, refreshUser]);

  // Pressing Back from Stripe can restore this page from the browser's
  // back/forward cache with the button still "Please wait...".
  useEffect(() => {
    const reset = (event) => event.persisted && setBillingSubmitting(false);
    window.addEventListener("pageshow", reset);
    return () => window.removeEventListener("pageshow", reset);
  }, []);

  // Wait for AuthContext to finish checking the stored token before
  // deciding whether to redirect, so a logged-in user isn't briefly bounced
  // to /login while their session is still being restored on page load.
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace state={{ from: "/account" }} />;

  async function handleSubmit(e) {
    e.preventDefault();
    setError("");
    setSuccess(false);
    setSubmitting(true);
    try {
      await api.changePassword(currentPassword, newPassword);
    } catch (err) {
      setError(err.message);
      setSubmitting(false);
      return;
    }
    // Changing the password bumps the account's token_version, so the
    // stored token stops working. Sign back in with the new password to
    // get a fresh one; if that fails, log out rather than leave a dead
    // session that looks logged in.
    try {
      await login(user.email, newPassword);
      setSuccess(true);
      setCurrentPassword("");
      setNewPassword("");
    } catch {
      logout();
    } finally {
      setSubmitting(false);
    }
  }

  // A subscription waiting on payment is fixed in the Stripe portal (new
  // card), not by buying a second one — the backend refuses that anyway.
  const needsPayment = ["past_due", "unpaid", "incomplete"].includes(user.subscription_status);
  const canManage = user.tier !== "free" || needsPayment;

  async function handleBillingClick() {
    setBillingError("");
    setBillingSubmitting(true);
    try {
      const { checkout_url, portal_url } = canManage
        ? await api.createPortalSession()
        : await api.createCheckoutSession();
      window.location.href = checkout_url || portal_url;
    } catch (err) {
      setBillingError(err.message);
      setBillingSubmitting(false);
    }
  }

  return (
    <>
      <Navbar />
      <main className="page">
        <section className="setup-card" style={{ marginTop: '40px', maxWidth: '400px', marginLeft: 'auto', marginRight: 'auto' }}>
          <div className="section-heading" style={{ textAlign: 'center' }}>
            <h2>Account</h2>
            <p style={{ color: 'var(--text-muted)' }}>{user.email}</p>
          </div>

          <div style={{ textAlign: 'center', marginBottom: '24px' }}>
            {checkoutResult === 'success' && (
              <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>Subscription updated. Thanks!</p>
            )}
            {checkoutResult === 'cancel' && (
              <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>Checkout canceled.</p>
            )}
            <p style={{ color: 'var(--text-muted)' }}>
              Plan: <strong>{user.tier === 'paid' ? 'Pro' : 'Free'}</strong>
              {user.subscription_status && user.subscription_status !== 'active' && ` (${user.subscription_status})`}
            </p>
            {user.tier === 'paid' && user.current_period_end && (
              <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
                Renews {new Date(user.current_period_end).toLocaleDateString(undefined, {
                  year: 'numeric',
                  month: 'long',
                  day: 'numeric',
                })}
              </p>
            )}
            {billingError && <p role="alert" style={{ color: 'var(--orange)', fontSize: '0.85rem' }}>{billingError}</p>}
            {/* Upgrading is a real Stripe subscription (sandbox/test mode
                right now). The one Pro feature today is the race preview
                (require_tier("paid") on POST /simulations/preview), which
                only appears where the server has it switched on. */}
            <p style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
              {user.tier === 'free'
                ? "Upgrading is a real subscription (test-mode Stripe right now — no real charge). Pro unlocks fact-checked race previews under your results, where the server has them switched on. Everyone runs the same prediction model."
                : "Your subscription is real (test-mode Stripe right now — no real charge) and includes fact-checked race previews under your results, where the server has them switched on."}
            </p>
            <div
              style={{
                textAlign: 'left',
                marginTop: '10px',
                marginBottom: '14px',
                border: '1px solid var(--border)',
                borderRadius: 'var(--radius-md)',
                padding: '12px 16px',
              }}
            >
              <p style={{ margin: 0, color: 'var(--text-main)', fontWeight: 700, fontSize: '0.85rem' }}>
                Coming soon to Pro
              </p>
              <p style={{ margin: '4px 0 8px', color: 'var(--text-muted)', fontSize: '0.8rem' }}>
                We've already trained and evaluated these models — Pro access to run them is on the roadmap:
              </p>
              <ul style={{ margin: 0, paddingLeft: '20px', color: 'var(--text-muted)', fontSize: '0.8rem' }}>
                <li>Random Forest</li>
                <li>LightGBM Ranker</li>
                <li>CatBoost Ranker</li>
                <li>Neural Network Ranker</li>
              </ul>
            </div>
            <button type="button" className="primary-button" onClick={handleBillingClick} disabled={billingSubmitting}>
              {billingSubmitting ? 'Please wait...' : canManage ? 'Manage Subscription' : 'Upgrade'}
            </button>
          </div>

          <form className="form-grid" style={{ gridTemplateColumns: '1fr', gap: '8px' }} onSubmit={handleSubmit}>
            <label htmlFor="account-current-password" className="sr-only">Current password</label>
            <input
              id="account-current-password"
              type="password"
              placeholder="Current password"
              autoComplete="current-password"
              required
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
            />
            <label htmlFor="account-new-password" className="sr-only">New password</label>
            <input
              id="account-new-password"
              type="password"
              placeholder="New password"
              autoComplete="new-password"
              required
              minLength={8}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
            {error && <p role="alert" style={{ color: 'var(--orange)', fontSize: '0.85rem' }}>{error}</p>}
            {success && <p role="status" style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>Password updated.</p>}
            <button type="submit" style={{ marginTop: '10px' }} disabled={submitting}>
              {submitting ? "Please wait..." : "Change Password"}
            </button>
          </form>
        </section>
      </main>
    </>
  );
}
