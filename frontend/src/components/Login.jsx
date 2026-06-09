import React, { useState } from "react";
import { api } from "../api";

export default function Login({ configured, authError }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const handleLogin = async () => {
    setLoading(true);
    setError("");
    try {
      const { auth_url } = await api.login();
      window.location.href = auth_url; // redirect to Facebook
    } catch (e) {
      setError(e.message);
      setLoading(false);
    }
  };

  return (
    <div className="card center">
      <h2>Connect your Meta Business account</h2>
      <p className="muted">
        Log in with Facebook to manage ad accounts and upload campaigns.
      </p>

      {authError && (
        <div className="alert alert-error">
          Login failed: <code>{authError}</code>
        </div>
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {!configured && (
        <div className="alert alert-info">
          The server isn't configured yet. Add <code>META_APP_ID</code> and{" "}
          <code>META_APP_SECRET</code> to <code>backend/.env</code>.
        </div>
      )}

      <button
        className="btn-primary"
        onClick={handleLogin}
        disabled={loading || !configured}
      >
        {loading ? "Redirecting…" : "Continue with Facebook"}
      </button>
    </div>
  );
}
