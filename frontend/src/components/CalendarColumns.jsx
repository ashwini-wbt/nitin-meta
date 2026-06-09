import React, { useEffect, useMemo, useState } from "react";

/**
 * Mac Finder-style two-column browser:
 *   col 1 — list of monthly campaigns
 *   col 2 — daily ad sets inside the selected month
 *
 * Re-renders live as `months` grows during onboarding setup, so the user
 * literally watches campaigns and ad sets stream in.
 *
 * Props:
 *   months   - array from CalendarSetupStatus.months
 *              [{month: "2026-01", campaign_id, name, days: [{date, adset_id, name}, ...]}]
 *   running  - bool — show a pulsing indicator on the most recent rows
 *   uploads  - optional UploadRecord[]; used to surface "X ads" per day
 */
export default function CalendarColumns({ months = [], running = false, uploads = [] }) {
  const [selectedMonth, setSelectedMonth] = useState(null);

  // Auto-select the latest month so the user sees fresh data while building.
  useEffect(() => {
    if (!months.length) return;
    const known = months.some((m) => m.month === selectedMonth);
    if (!known) setSelectedMonth(months[months.length - 1].month);
  }, [months.map((m) => m.month).join(","), selectedMonth]);

  const activeMonth = useMemo(
    () => months.find((m) => m.month === selectedMonth) || null,
    [months, selectedMonth]
  );

  const adsByDate = useMemo(() => {
    const m = {};
    for (const u of uploads || []) {
      if (!u?.date) continue;
      m[u.date] = (m[u.date] || 0) + 1;
    }
    return m;
  }, [uploads]);

  const latestMonthKey = months.length ? months[months.length - 1].month : null;
  const latestDateKey =
    activeMonth?.days?.length
      ? activeMonth.days[activeMonth.days.length - 1].date
      : null;

  return (
    <div className="finder">
      {/* Column 1: months / campaigns */}
      <div className="finder-col">
        <div className="finder-col-header">
          <span>Campaigns</span>
          <span>{months.length}</span>
        </div>
        <div className="finder-col-body">
          {months.length === 0 ? (
            <div className="finder-empty">
              {running ? "Waiting for first campaign…" : "No campaigns yet."}
            </div>
          ) : (
            months.map((m) => (
              <div
                key={m.month}
                className={
                  "finder-row" +
                  (activeMonth?.month === m.month ? " selected" : "")
                }
                onClick={() => setSelectedMonth(m.month)}
              >
                <div className="finder-row-title">
                  <strong>{m.name || m.month}</strong>
                  <span className="muted">{m.days?.length || 0}</span>
                </div>
                <div className="muted">
                  {running && m.month === latestMonthKey && (
                    <span className="finder-pulse" />
                  )}
                  <code>{m.campaign_id}</code>
                </div>
              </div>
            ))
          )}
        </div>
      </div>

      {/* Column 2: daily ad sets for the selected month */}
      <div className="finder-col">
        <div className="finder-col-header">
          <span>Ad sets {activeMonth ? `· ${activeMonth.month}` : ""}</span>
          <span>{activeMonth?.days?.length || 0}</span>
        </div>
        <div className="finder-col-body">
          {!activeMonth ? (
            <div className="finder-empty">Pick a campaign on the left.</div>
          ) : activeMonth.days?.length === 0 ? (
            <div className="finder-empty">
              {running ? "Waiting for first ad set…" : "No ad sets yet."}
            </div>
          ) : (
            activeMonth.days.map((d) => {
              const adsHere = adsByDate[d.date] || 0;
              return (
                <div key={d.date} className="finder-row">
                  <div className="finder-row-title">
                    <strong>{d.date}</strong>
                    {adsHere > 0 && (
                      <span className="muted">
                        {adsHere} ad{adsHere === 1 ? "" : "s"}
                      </span>
                    )}
                  </div>
                  <div className="muted">
                    {running && d.date === latestDateKey && (
                      <span className="finder-pulse" />
                    )}
                    <code>{d.adset_id}</code>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
