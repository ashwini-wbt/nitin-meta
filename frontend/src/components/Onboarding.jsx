import React, { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import CalendarColumns from "./CalendarColumns";

/**
 * Onboarding wizard for the currently-selected ad_account.
 *
 *   Step 1 — confirm the ad account + pick a Facebook Page
 *   Step 2 — poll /api/accounts/setup/{id} until "complete"
 *
 * The account itself is chosen at the App level (top dropdown). This
 * component is remounted (key={selectedId}) whenever that selection
 * changes, so every render is guaranteed to be about one account.
 *
 * Props:
 *   account   - the currently-selected ad account object (id, name, ...)
 *   pages     - list of available FB pages
 *   onComplete(setup) - called when setup finishes successfully
 */
export default function Onboarding({ account, pages, initialSetup = null, onComplete }) {
  const [step, setStep] = useState(
    initialSetup && initialSetup.status !== "complete" ? 2 : 1
  );
  const [pageId, setPageId] = useState(pages[0]?.id || "");
  const [setup, setSetup] = useState(initialSetup);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const page = pages.find((p) => p.id === pageId) || null;
  const year = new Date().getFullYear();

  // Keep pageId in sync with the available pages.
  useEffect(() => {
    if (!pageId && pages.length) setPageId(pages[0].id);
  }, [pages]);

  useEffect(() => {
    if (initialSetup?.page_id) setPageId(initialSetup.page_id);
    setSetup(initialSetup);
    setStep(initialSetup && initialSetup.status !== "complete" ? 2 : 1);
  }, [initialSetup?.ad_account_id, initialSetup?.status, initialSetup?.page_id]);

  // Poll setup state every 2s until complete.
  useEffect(() => {
    if (!account?.id) return;
    if (!setup || setup.status === "complete") return;
    const id = setInterval(async () => {
      try {
        const s = await api.getSetup(account.id);
        setSetup(s);
        if (s.status === "complete") {
          clearInterval(id);
          onComplete && onComplete(s);
        }
      } catch (e) {
        setError(e.message);
        clearInterval(id);
      }
    }, 2000);
    return () => clearInterval(id);
  }, [setup?.status, account?.id]);

  const start = async () => {
    if (!account?.id) {
      setError("No ad account selected. Pick one in the top dropdown first.");
      return;
    }
    setError("");
    setBusy(true);
    try {
      const s = await api.startSetup({
        ad_account_id: account.id,
        page_id: pageId,
        year,
      });
      setSetup(s);
      setStep(2);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  const pct = useMemo(() => {
    if (!setup || !setup.progress_total) return 0;
    return Math.min(100, Math.round((setup.progress_done / setup.progress_total) * 100));
  }, [setup]);

  // -------- empty state -------- //
  if (!account) {
    return (
      <div className="card">
        <h2>Pick an ad account</h2>
        <p className="muted">
          Use the dropdown above to choose which ad account to set up.
        </p>
      </div>
    );
  }

  // -------- Step 1: confirm account + pick page --------
  if (step === 1) {
    return (
      <div className="card">
        <h2>Set up {account.name || account.id}</h2>
        <p className="muted">
          We'll pre-build {year}'s campaigns and a daily ad set for every day of
          the year in this ad account. After that, every ad you upload is
          automatically routed to the right day.
        </p>

        <div
          className="alert alert-info"
          style={{ marginTop: 12, marginBottom: 12 }}
        >
          <div>
            <strong>Ad account:</strong> {account.name || account.id}{" "}
            ({account.currency || "—"})
          </div>
          <div className="muted" style={{ marginTop: 2 }}>
            <code>{account.id}</code>{" "}
            {account.account_id ? <>· {account.account_id}</> : null}
          </div>
          <div className="muted" style={{ marginTop: 6, fontSize: 12 }}>
            Wrong account? Pick a different one from the dropdown above —
            this screen will reset.
          </div>
        </div>

        <label>Facebook Page</label>
        {pages.length === 0 ? (
          <p className="muted">
            No Pages available. Your Meta login must have access to at least one Page.
          </p>
        ) : (
          <select value={pageId} onChange={(e) => setPageId(e.target.value)}>
            {pages.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        )}

        <div className="muted" style={{ marginTop: 16 }}>
          <strong>What we'll create in Meta:</strong>
          <ul>
            <li>12 campaigns — one per month — objective <code>OUTCOME_SALES</code>, PAUSED</li>
            <li>~365 ad sets — one per day — LINK_CLICKS, IMPRESSIONS, India, ₹100/day, PAUSED</li>
          </ul>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        <button
          className="btn-primary"
          disabled={!pageId || busy}
          onClick={start}
          style={{ marginTop: 14 }}
        >
          {busy ? "Starting…" : `Build ${year} calendar for this account`}
        </button>
      </div>
    );
  }

  // -------- Step 2: progress + result --------
  return (
    <div className="card">
      <h2>Building {setup?.year || year} calendar</h2>
      <p className="muted">
        Creating campaigns and daily ad sets in{" "}
        <strong>{account.name || account.id}</strong> (<code>{account.id}</code>)
        {page ? <> for page <strong>{page.name}</strong></> : null}.
        This takes a couple of minutes. The backend keeps retrying until onboarding completes.
      </p>

      <div style={{ margin: "16px 0" }}>
        <div
          style={{
            background: "#eef0f3",
            borderRadius: 8,
            overflow: "hidden",
            height: 14,
          }}
        >
          <div
            style={{
              width: `${pct}%`,
              height: "100%",
              background: setup?.status === "error" ? "#d33" : "#2c7be5",
              transition: "width 250ms ease",
            }}
          />
        </div>
        <div className="muted" style={{ marginTop: 6 }}>
          {setup?.progress_done || 0} / {setup?.progress_total || 0} created · status:{" "}
          <code>{setup?.status || "starting"}</code>
        </div>
      </div>

      {setup?.status === "error" && (
        <div className="alert alert-error">
          Setup hit an error: {setup.error || "unknown"}. The backend will retry automatically.
        </div>
      )}

      {setup?.status === "complete" && (
        <div className="alert alert-success">
          Done — {setup.months?.length || 0} campaigns and{" "}
          {setup.months?.reduce((n, m) => n + (m.days?.length || 0), 0)} ad sets ready.
        </div>
      )}

      {/* Live Finder-style view of what's been built so far. */}
      <CalendarColumns
        months={setup?.months || []}
        running={setup?.status === "running" || setup?.status === "pending"}
      />
    </div>
  );
}
