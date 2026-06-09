import React from "react";
import CalendarColumns from "./CalendarColumns";

/**
 * Calendar tab — Finder-style two-column browser over the pre-built calendar.
 * Same component used live during onboarding; here we just feed it the
 * completed setup + upload counts.
 */
export default function Calendar({ setup, uploads = [] }) {
  if (!setup) {
    return (
      <div className="card">
        <p className="muted">No calendar to show yet.</p>
      </div>
    );
  }

  return (
    <div className="card">
      <h2>
        Calendar — {setup.year || ""}{" "}
        <span className="pill">{setup.status}</span>
      </h2>
      <p className="muted">
        Ad account <code>{setup.ad_account_id}</code> · Page{" "}
        <code>{setup.page_id || "—"}</code>
      </p>

      <CalendarColumns
        months={setup.months || []}
        uploads={uploads}
        running={false}
      />
    </div>
  );
}
