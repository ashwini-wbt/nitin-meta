import React, { useEffect, useState } from "react";
import { api } from "./api";
import Login from "./components/Login";
import Onboarding from "./components/Onboarding";
import CampaignForm from "./components/CampaignForm";
import Calendar from "./components/Calendar";

function CustomDropdown({ options, value, onChange }) {
  const [isOpen, setIsOpen] = useState(false);
  const dropdownRef = React.useRef(null);

  React.useEffect(() => {
    const handleClickOutside = (event) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target)) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  const selectedOption = options.find(o => o.value === value);

  return (
    <div className="custom-select-container" ref={dropdownRef}>
      <div 
        className={`custom-select-trigger ${isOpen ? 'open' : ''}`}
        onClick={() => setIsOpen(!isOpen)}
      >
        <span>{selectedOption ? selectedOption.label : 'Select...'}</span>
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="6 9 12 15 18 9"></polyline>
        </svg>
      </div>
      {isOpen && (
        <div className="custom-select-options">
          {options.map((opt) => (
            <div 
              key={opt.value} 
              className={`custom-select-option ${opt.value === value ? 'selected' : ''}`}
              onClick={() => {
                onChange(opt.value);
                setIsOpen(false);
              }}
            >
              {opt.label}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const currentYear = new Date().getFullYear();
  const [loading, setLoading] = useState(true);
  const [auth, setAuth] = useState({ authenticated: false, configured: false });
  const [accounts, setAccounts] = useState([]);
  const [pages, setPages] = useState([]);
  const [selectedId, setSelectedId] = useState("");
  const [setups, setSetups] = useState([]);          // all setups for this session
  const [uploads, setUploads] = useState([]);
  const [tab, setTab] = useState("upload");          // "upload" | "calendar"
  const [error, setError] = useState("");
  const [authError, setAuthError] = useState("");

  // Read ?auth_error / ?auth=success from OAuth redirect, then clean URL.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("auth_error")) setAuthError(params.get("auth_error"));
    if (params.has("auth") || params.has("auth_error")) {
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, []);

  const loadAfterAuth = async () => {
    const [accs, pgs, sus] = await Promise.all([
      api.adAccounts(),
      api.pages(),
      api.listSetups().catch(() => []),
    ]);
    setAccounts(accs);
    setPages(pgs);
    setSetups(sus);
    setSelectedId(accs[0]?.id || "");
  };

  const loadStatus = async () => {
    try {
      const s = await api.status();
      setAuth(s);
      if (s.authenticated) await loadAfterAuth();
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { loadStatus(); }, []);

  // Refresh uploads when an account is selected so Calendar can show counts.
  useEffect(() => {
    if (!selectedId) return;
    api.uploads().then(setUploads).catch(() => {});
  }, [selectedId]);

  const logout = async () => {
    await api.logout();
    setAuth({ authenticated: false, configured: auth.configured });
    setAccounts([]); setPages([]); setSetups([]); setUploads([]);
  };

  if (loading) {
    return (
      <div className="app">
        <div className="card center">Loading…</div>
      </div>
    );
  }

  if (!auth.authenticated) {
    return (
      <div className="app">
        <Topbar auth={auth} onLogout={logout} />
        {error && <div className="alert alert-error">{error}</div>}
        <Login configured={auth.configured} authError={authError} />
      </div>
    );
  }

  const selectedAccount = accounts.find((a) => a.id === selectedId) || null;
  const selectedSetup =
    setups.find((s) => s.ad_account_id === selectedId && s.year === currentYear) || null;
  const needsOnboarding = !selectedSetup || selectedSetup.status !== "complete";

  const accountOptions = accounts.map(a => ({
    value: a.id,
    label: `${a.name || a.id} (${a.currency}) · ${a.account_id || a.id}`
  }));

  return (
    <div className="app">
      <Topbar auth={auth} onLogout={logout} />
      {error && <div className="alert alert-error">{error}</div>}

      {accounts.length > 1 && (
        <div className="card">
          <label>Ad account</label>
          <CustomDropdown 
            options={accountOptions}
            value={selectedId}
            onChange={(val) => setSelectedId(val)}
          />
        </div>
      )}

      {needsOnboarding ? (
        <Onboarding
          /* Re-mount whenever the selected account changes so all internal
             state (step, setup, polling) resets cleanly. Without this, the
             wizard keeps polling for whichever account it was first opened
             with, even after the user picks a different one in the dropdown. */
          key={selectedId}
          account={selectedAccount}
          pages={pages}
          initialSetup={selectedSetup}
          onComplete={async () => {
            const sus = await api.listSetups();
            setSetups(sus);
          }}
        />
      ) : (
        <>
          <div className="card" style={{ display: "flex", gap: 8 }}>
            <button
              className={tab === "upload" ? "btn-primary" : "btn-ghost"}
              onClick={() => setTab("upload")}
            >
              Upload ad
            </button>
            <button
              className={tab === "calendar" ? "btn-primary" : "btn-ghost"}
              onClick={() => setTab("calendar")}
            >
              Calendar
            </button>
          </div>

          {tab === "upload" ? (
            <CampaignForm account={selectedAccount} setup={selectedSetup} />
          ) : (
            <Calendar setup={selectedSetup} uploads={uploads} />
          )}
        </>
      )}
    </div>
  );
}

function Topbar({ auth, onLogout }) {
  return (
    <div className="topbar">
      <h1>Meta Ads Automation</h1>
      {auth.authenticated && (
        <div>
          <span className="muted" style={{ marginRight: 12 }}>
            {auth.user_name}
          </span>
          <button className="btn-ghost" onClick={onLogout}>
            Log out
          </button>
        </div>
      )}
    </div>
  );
}
