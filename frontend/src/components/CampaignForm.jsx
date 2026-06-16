import React, { useEffect, useState, useRef } from "react";
import { api } from "../api";
import * as XLSX from "xlsx";

const FORMATS = ["Image", "Video", "Carousel"];
const LIVE_STATUSES = ["Paused", "Live"];
const CTA_TYPES = [
  "LEARN_MORE", "SHOP_NOW", "SIGN_UP", "SUBSCRIBE",
  "DOWNLOAD", "GET_OFFER", "CONTACT_US",
];
const DEV_DRAFT_STORAGE_KEY = "campaign-form-dev-draft-v2";
const TRANSIENT_STATES = [
  "Submitting request…",
  "Downloading media from link…",
  "Uploading media to Meta…",
  "Waiting for video processing…",
  "Creating creative + ad in the day's ad set…",
];

const today = () => new Date().toISOString().slice(0, 10);

const initialForm = {
  ad_name: "",
  date: today(),
  product: "",
  format: "Image",
  source: "",
  primary_text: "",
  headline: "",
  landing_page_url: "",
  file_drive_link: "",
  live_status: "Paused",
  call_to_action_type: "LEARN_MORE",
};

export default function CampaignForm({ account }) {
  const [form, setForm] = useState(() => {
    if (!import.meta.env.DEV) return initialForm;
    try {
      const saved = localStorage.getItem(DEV_DRAFT_STORAGE_KEY);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed?.form) return parsed.form;
      }
    } catch (_) {
      // ignore
    }
    return initialForm;
  });

  const set = (field) => (e) => setForm({ ...form, [field]: e.target.value });

  // Single Upload states
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const [records, setRecords] = useState([]);
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState("");

  // Bulk Upload states
  const [activeTab, setActiveTab] = useState("single");
  const [bulkText, setBulkText] = useState("");
  const [bulkQueue, setBulkQueue] = useState([]);
  const [bulkUploading, setBulkUploading] = useState(false);
  const [rateLimit, setRateLimit] = useState(null);
  const [batchId, setBatchId] = useState(null);
  const [uploadStateIndex, setUploadStateIndex] = useState(0);
  
  // Timer states for avg upload time
  const [avgUploadTime, setAvgUploadTime] = useState(null);
  const uploadTimers = useRef({});

  const [fallbackPixelId, setFallbackPixelId] = useState(() => localStorage.getItem("fallback_pixel_id") || "");
  const handleFallbackPixelChange = (e) => {
    setFallbackPixelId(e.target.value);
    localStorage.setItem("fallback_pixel_id", e.target.value);
  };
  useEffect(() => {
    if (!import.meta.env.DEV) return;
    localStorage.setItem(DEV_DRAFT_STORAGE_KEY, JSON.stringify({ form }));
  }, [form]);

  // Single upload animation
  useEffect(() => {
    if (!busy && !bulkUploading) { setUploadStateIndex(0); return; }
    const id = setInterval(() => {
      setUploadStateIndex((idx) => Math.min(idx + 1, TRANSIENT_STATES.length - 1));
    }, 3000);
    return () => clearInterval(id);
  }, [busy, bulkUploading]);

  const loadUploads = async () => {
    try { setRecords(await api.uploads()); } catch (_) { /* ignore */ }
  };
  useEffect(() => { loadUploads(); }, []);

  // Live routing preview — refetch on date/account change.
  useEffect(() => {
    if (!account?.id || !form.date) {
      setPreview(null);
      setPreviewError("");
      return;
    }
    let cancelled = false;
    setPreviewError("");
    api
      .previewRoute({ ad_account_id: account.id, date: form.date })
      .then((p) => { if (!cancelled) setPreview(p); })
      .catch((e) => {
        if (cancelled) return;
        setPreview(null);
        setPreviewError(e.message);
      });
    return () => { cancelled = true; };
  }, [account?.id, form.date]);

  // ==== BULK UPLOAD LOGIC ====
  useEffect(() => {
    if (!batchId) return;
    
    const interval = setInterval(async () => {
      try {
        const data = await api.getBulkStatus(batchId);
        if (!data || !data.jobs) return;
        
        if (data.rate_limit) {
          setRateLimit(data.rate_limit);
        }
        
        setBulkQueue((prevQueue) => {
          return prevQueue.map((ad, i) => {
            const job = data.jobs[i];
            if (!job) return ad;
            
            const currentStatus = job.status === 'uploading' ? 'Uploading...' : 
                      job.status === 'done' ? 'Done' : 
                      job.status === 'error' ? 'Error' : 'Pending';
            
            // Time tracking logic
            if (currentStatus === 'Uploading...' && !uploadTimers.current[i]) {
                uploadTimers.current[i] = { start: Date.now() };
            } else if ((currentStatus === 'Done' || currentStatus === 'Error') && uploadTimers.current[i] && !uploadTimers.current[i].end) {
                uploadTimers.current[i].end = Date.now();
                uploadTimers.current[i].duration = uploadTimers.current[i].end - uploadTimers.current[i].start;
            }

            return {
              ...ad,
              status: currentStatus,
              error: job.error_log ? job.error_log.message || "Failed" : null,
              metaError: job.error_log?.meta_error || null,
              stage: job.stage || null
            };
          });
        });

        // Calculate and update average upload time
        const completed = Object.values(uploadTimers.current).filter(t => t.duration);
        if (completed.length > 0) {
            const total = completed.reduce((sum, t) => sum + t.duration, 0);
            const avgMs = total / completed.length;
            setAvgUploadTime(Math.round(avgMs / 1000));
        }

        const allDone = data.jobs.every(j => j.status === 'done' || j.status === 'error');
        if (allDone) {
          setBulkUploading(false);
          clearInterval(interval);
          setBatchId(null);
          loadUploads();
        }
      } catch (e) {
        console.error("Failed to poll status", e);
      }
    }, 2000);
    
    return () => clearInterval(interval);
  }, [batchId]);

  const handleFetchSheet = async () => {
    if (!bulkText.includes("docs.google.com/spreadsheets")) {
      alert("Please paste a valid Google Sheets URL");
      return;
    }
    
    try {
      const match = bulkText.match(/\/d\/([a-zA-Z0-9-_]+)/);
      if (!match) throw new Error("Invalid sheet URL format");
      const sheetId = match[1];
      const csvUrl = `https://docs.google.com/spreadsheets/d/${sheetId}/export?format=csv`;
      
      const res = await fetch(csvUrl);
      if (!res.ok) throw new Error("Could not access sheet. Is it 'Anyone with the link'?");
      
      const csvText = await res.text();
      if (csvText.startsWith("<!DOCTYPE html>")) throw new Error("Sheet is private. Change sharing to 'Anyone with the link'.");

      const workbook = XLSX.read(csvText, { type: 'string' });
      const sheetName = workbook.SheetNames[0];
      const json = XLSX.utils.sheet_to_json(workbook.Sheets[sheetName]);
      
      const parsedQueue = [];
      for (const rawRow of json) {
        // Normalize keys to lowercase and trim spaces
        const row = {};
        for (const key in rawRow) {
          row[key.trim().toLowerCase()] = rawRow[key];
        }
        
        // Helper to find a key that contains any of the search strings
        const findKey = (searchStrings) => {
          for (const k in row) {
            if (searchStrings.some(s => k.includes(s))) return row[k];
          }
          return "";
        };

        let parsedDate = findKey(["date", "month"]);
        if (parsedDate) {
          if (!isNaN(Number(parsedDate)) && Number(parsedDate) > 10000) {
            // It's an Excel serial date number (e.g., 46082.00011574074)
            // Excel dates are days since 1899-12-30.
            const excelDays = Number(parsedDate);
            const dateObj = new Date(Date.UTC(1899, 11, 30) + excelDays * 24 * 60 * 60 * 1000);
            parsedDate = dateObj.toISOString().split('T')[0];
          } else {
            // It's a string like "January 2026"
            const parsed = new Date(String(parsedDate));
            if (!isNaN(parsed)) {
              const offset = parsed.getTimezoneOffset();
              parsedDate = new Date(parsed.getTime() - (offset*60*1000)).toISOString().split('T')[0];
            } else {
              parsedDate = String(parsedDate);
            }
          }
        } else {
          parsedDate = new Date().toISOString().split('T')[0];
        }
        
        // Final fallback: Ensure it's a string
        parsedDate = String(parsedDate);
        
        const ad = {
          ad_name: findKey(["ad name", "adname", "name"]),
          date: parsedDate,
          product: findKey(["product"]),
          source: findKey(["source", "platform"]),
          primary_text: findKey(["primary text", "caption"]),
          headline: findKey(["headline"]),
          landing_page_url: findKey(["landing page", "url", "link"]) || "",
          file_drive_link: findKey(["drive", "video", "image", "file"]),
          status: "Pending",
          error: null
        };
        
        ad.format = findKey(["format"]) || (ad.file_drive_link && ad.file_drive_link.includes("folder") ? "carousel" : "image");

        
        // Remove trailing/leading spaces from URL
        ad.file_drive_link = (ad.file_drive_link || "").trim();
        
        if (ad.ad_name && ad.file_drive_link && ad.file_drive_link.startsWith("http")) {
          parsedQueue.push(ad);
        }
      }
      
      if (parsedQueue.length === 0) {
        alert("No valid rows found. Please check column names.");
        return;
      }
      
      setBulkQueue(parsedQueue);
    } catch (err) {
      alert("Error reading sheet: " + err.message);
    }
  };

  const startBulkUpload = async () => {
    if (bulkQueue.length === 0) return;
    setBulkUploading(true);
    setAvgUploadTime(null);
    uploadTimers.current = {};
    
    const payload = bulkQueue.map(ad => ({
      ad_name: ad.ad_name,
      date: ad.date,
      product: ad.product,
      format: ad.format.toLowerCase(),
      source: ad.source,
      primary_text: ad.primary_text,
      headline: ad.headline,
      landing_page_url: ad.landing_page_url,
      file_drive_link: ad.file_drive_link,
      live_status: "Paused", 
      fallback_pixel_id: fallbackPixelId,
    }));
    
    try {
      const result = await api.startBulkUpload(account.id, payload);
      setBatchId(result.batch_id);
    } catch (err) {
      alert("Failed to start bulk upload: " + err.message);
      setBulkUploading(false);
    }
  };

  // ==== SINGLE UPLOAD LOGIC ====
  const submit = async (e) => {
    e.preventDefault();
    if (!account?.id) return;

    setError(null);
    setResult(null);
    setBusy(true);
    setUploadStateIndex(0);

    try {
      const payload = {
        ad_account_id: account.id,
        ad_name: form.ad_name,
        date: form.date,
        product: form.product,
        format: form.format.toLowerCase(),
        source: form.source,
        primary_text: form.primary_text,
        headline: form.headline,
        landing_page_url: form.landing_page_url,
        file_drive_link: form.file_drive_link,
        live_status: form.live_status,
        call_to_action_type: form.call_to_action_type,
        fallback_pixel_id: fallbackPixelId,
      };

      if (form.format === "Carousel") {
        const lines = form.file_drive_link.split("\n").map((l) => l.trim()).filter(Boolean);
        payload.media_links = lines;
        payload.file_drive_link = "";
      }

      const res = await api.uploadCampaign(payload);
      setResult(res);
      setForm((prev) => ({ ...prev, ad_name: "" }));
      loadUploads();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (!account) return null;

  const bulkStats = {
    total: bulkQueue.length,
    done: bulkQueue.filter(ad => ad.status === 'Done').length,
    error: bulkQueue.filter(ad => ad.status === 'Error').length,
    pending: bulkQueue.filter(ad => ad.status === 'Pending' || ad.status === 'Uploading...').length,
  };

  return (
    <>
      <div className="card" style={{ marginBottom: "20px", padding: "15px", backgroundColor: "#f9f9f9", border: "1px solid #ddd" }}>
        <h4 style={{ margin: "0 0 10px 0", fontSize: "14px" }}>Tracking Pixel Settings</h4>
        <p className="muted" style={{ margin: "0 0 10px 0", fontSize: "12px" }}>
          The backend will auto-fetch your Pixel. If it fails (Tracking Pixel Required error), it will fallback to this ID.
        </p>
        <div>
          <input 
            type="text" 
            value={fallbackPixelId} 
            onChange={handleFallbackPixelChange} 
            placeholder="Default Pixel ID (Optional)"
            style={{ width: "250px" }}
          />
        </div>
      </div>

      <div style={{ marginBottom: "20px", display: "flex", gap: "10px" }}>
        <button 
          className={activeTab === "single" ? "btn-primary" : "btn-secondary"} 
          onClick={() => setActiveTab("single")}
        >
          Single Upload
        </button>
        <button 
          className={activeTab === "bulk" ? "btn-primary" : "btn-secondary"} 
          onClick={() => setActiveTab("bulk")}
        >
          Bulk Upload (Google Sheets)
        </button>
      </div>

      {activeTab === "single" ? (
        <form onSubmit={submit}>
          <div className="card">
            <h2>
              New ad <span className="pill">{account?.currency || ""}</span>
            </h2>
            <p className="muted">
              Uploading to <strong>{account?.name || account?.id}</strong>.
              Campaign + ad set are picked automatically from the date.
            </p>

            <div className="row">
              <div>
                <label>Ad Name</label>
                <input value={form.ad_name} onChange={set("ad_name")} required />
              </div>
              <div>
                <label>Date</label>
                <input type="date" value={form.date} onChange={set("date")} required />
              </div>
            </div>

            {preview && (
              <div className="alert alert-info" style={{ marginTop: 4 }}>
                Will go to <strong>Campaign:</strong>{" "}
                <code>{preview.campaign_name}</code>{" "}→{" "}
                <strong>Ad set:</strong> <code>{preview.adset_name}</code>
                <div className="muted" style={{ marginTop: 4 }}>
                  campaign_id <code>{preview.campaign_id}</code> · adset_id{" "}
                  <code>{preview.adset_id}</code>
                </div>
              </div>
            )}
            {previewError && !preview && (
              <div className="alert alert-error" style={{ marginTop: 4 }}>
                {previewError}
              </div>
            )}

            <div className="row">
              <div>
                <label>Format</label>
                <select value={form.format} onChange={set("format")}>
                  {FORMATS.map((f) => <option key={f}>{f}</option>)}
                </select>
              </div>
              <div>
                <label>Call to action</label>
                <select value={form.call_to_action_type} onChange={set("call_to_action_type")}>
                  {CTA_TYPES.map((c) => <option key={c}>{c}</option>)}
                </select>
              </div>
            </div>

            <div className="row">
              <div>
                <label>Product</label>
                <input value={form.product} onChange={set("product")} placeholder="e.g. Pro Plan" />
              </div>
              <div>
                <label>Source</label>
                <input value={form.source} onChange={set("source")} placeholder="e.g. designer / agency" />
              </div>
            </div>

            <label>Primary Text</label>
            <textarea value={form.primary_text} onChange={set("primary_text")} required />

            <label>Headline</label>
            <input value={form.headline} onChange={set("headline")} />

            <label>Landing Page URL</label>
            <input
              type="url"
              value={form.landing_page_url}
              onChange={set("landing_page_url")}
              placeholder="https://example.com/offer"
              required
            />

            <label>
              File Drive Link{" "}
              {form.format === "Carousel" ? "(2–10 image links)" :
               form.format === "Video"    ? "(video)" : "(image)"}
            </label>
            {form.format === "Carousel" ? (
              <textarea
                value={form.file_drive_link}
                onChange={set("file_drive_link")}
                placeholder={"One image link per line:\nhttps://drive.google.com/file/d/AAA/view\nhttps://drive.google.com/file/d/BBB/view"}
                required
              />
            ) : (
              <input
                type="url"
                value={form.file_drive_link}
                onChange={set("file_drive_link")}
                placeholder={form.format === "Video"
                  ? "https://drive.google.com/file/d/.../view  (a video file)"
                  : "https://drive.google.com/file/d/.../view"}
                required
              />
            )}
            <p className="muted">
              Google Drive links must be shared as <strong>"Anyone with the link."</strong>{" "}
              Direct file URLs also work.
            </p>

            <label>Live Status</label>
            <select value={form.live_status} onChange={set("live_status")}>
              {LIVE_STATUSES.map((s) => <option key={s}>{s}</option>)}
            </select>
            <p className="muted">
              "Paused" creates the ad without spending. "Live" sets it ACTIVE immediately.
            </p>
          </div>

          <div className="card">
            {busy && (
              <div className="alert alert-info">
                <strong>In progress:</strong> {TRANSIENT_STATES[uploadStateIndex]}
              </div>
            )}
            {error && (
              <div className="alert alert-error">
                <div>{error.message}</div>
                {(error.stage || error.functionName) && (
                  <div className="muted" style={{ marginTop: 6 }}>
                    Stage: <code>{error.stage || "unknown"}</code> · Function:{" "}
                    <code>{error.functionName || "unknown"}</code>
                  </div>
                )}
                {error.metaError && (
                  <div className="muted" style={{ marginTop: 6 }}>
                    Meta: <code>{JSON.stringify(error.metaError)}</code>
                  </div>
                )}
              </div>
            )}
            {result && (
              <div className="alert alert-success">
                <strong>Uploaded.</strong> {result.message}
                <div className="muted" style={{ marginTop: 6 }}>
                  Campaign <code>{result.campaign_id}</code> · Ad set{" "}
                  <code>{result.adset_id}</code> · Ad <code>{result.ad_id}</code>
                </div>
              </div>
            )}
            <button className="btn-primary" type="submit" disabled={busy || !preview}>
              {busy ? "Uploading to Meta…" : "Upload to ad set"}
            </button>
          </div>
        </form>
      ) : (
        // --- BULK AD FORM ---
        <div style={{ display: 'flex', gap: '20px', flexWrap: 'wrap' }}>
          {/* LEFT SIDE: INPUT */}
          <div className="card" style={{ flex: '1 1 400px' }}>
            <h2>Bulk Google Sheet Upload</h2>
            <p className="muted">Paste a link to your Google Sheet below. It will automatically download and map the columns!</p>
            <p className="muted" style={{color: 'red'}}><strong>Important:</strong> Click "Share" in Google Sheets and set it to "Anyone with the link".</p>
            <p className="muted"><strong>Required columns:</strong> Ad Name, Date, Primary Text, Landing Page URL, File Drive Link</p>
            
            <input 
              type="url"
              value={bulkText} 
              onChange={(e) => setBulkText(e.target.value)} 
              placeholder="https://docs.google.com/spreadsheets/d/..."
              style={{ width: '100%', marginBottom: '10px' }}
            />
            <button className="btn-secondary" onClick={handleFetchSheet}>Fetch & Parse Sheet</button>

            {bulkQueue.length > 0 && (
              <div style={{ marginTop: '20px' }}>
                <div className="alert alert-info">
                  Parsed <strong>{bulkQueue.length}</strong> ads successfully.
                </div>
                <button 
                  className="btn-primary" 
                  onClick={startBulkUpload} 
                  disabled={bulkUploading}
                  style={{ width: '100%', marginTop: '10px' }}
                >
                  {bulkUploading ? "Uploading Ads..." : `Start Bulk Upload (${bulkQueue.length} ads)`}
                </button>
              </div>
            )}
          </div>

          {/* RIGHT SIDE: LIVE TRACKER */}
          <div className="card" style={{ flex: '2 1 500px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
              <h2>Live Upload Tracker</h2>
              <div style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
                {avgUploadTime !== null && avgUploadTime > 0 && (
                  <div style={{
                    padding: '4px 8px', 
                    borderRadius: '4px', 
                    fontSize: '0.85em',
                    fontWeight: 'bold',
                    backgroundColor: '#e2e3e5',
                    color: '#383d41',
                  }}>
                    ⏱️ Avg Time: {avgUploadTime}s
                  </div>
                )}
                {rateLimit && (
                  <div style={{
                    padding: '4px 8px', 
                    borderRadius: '4px', 
                    fontSize: '0.85em',
                    fontWeight: 'bold',
                    backgroundColor: rateLimit.forced_wait_seconds > 0 ? '#ffcccc' : 
                                     rateLimit.app_score >= 85 ? '#fff3cd' : '#d4edda',
                    color: rateLimit.forced_wait_seconds > 0 ? '#cc0000' : 
                           rateLimit.app_score >= 85 ? '#856404' : '#155724',
                  }}>
                    Meta API: {rateLimit.app_score}% 
                    {rateLimit.forced_wait_seconds > 0 && ` (Paused: ${Math.ceil(rateLimit.forced_wait_seconds)}s)`}
                  </div>
                )}
              </div>
            </div>

            {bulkQueue.length > 0 && (
              <div style={{ display: 'flex', gap: '10px', marginBottom: '16px', fontSize: '0.9em' }}>
                <span style={{ background: '#f1f5f9', padding: '4px 10px', borderRadius: '12px', fontWeight: '600' }}>
                  Total: {bulkStats.total}
                </span>
                <span style={{ background: '#ecfdf5', color: '#10b981', padding: '4px 10px', borderRadius: '12px', fontWeight: '600' }}>
                  ✅ Done: {bulkStats.done}
                </span>
                <span style={{ background: '#fef2f2', color: '#ef4444', padding: '4px 10px', borderRadius: '12px', fontWeight: '600' }}>
                  ❌ Error: {bulkStats.error}
                </span>
                <span style={{ background: '#fffbeb', color: '#d97706', padding: '4px 10px', borderRadius: '12px', fontWeight: '600' }}>
                  ⏳ Pending: {bulkStats.pending}
                </span>
              </div>
            )}

            {bulkUploading && <p className="muted" style={{color: '#0066cc'}}>⏳ Ping: {TRANSIENT_STATES[uploadStateIndex]}</p>}
            
            {bulkQueue.length === 0 ? (
              <p className="muted">No ads parsed yet. Paste data on the left to begin.</p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxHeight: '280px', overflowY: 'auto', paddingRight: '10px' }}>
                {bulkQueue.map((ad, i) => (
                  <div 
                    key={i} 
                    style={{ 
                    display: 'flex', 
                    flexDirection: 'column',
                    padding: '12px',
                    borderRadius: '8px',
                    border: '1px solid #eee',
                    backgroundColor: ad.status === 'Uploading...' ? '#f0f8ff' : 
                                     ad.status === 'Done' ? '#f0fff0' : 
                                     ad.status === 'Error' ? '#fff0f0' : '#f9f9f9' 
                  }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '10px' }}>
                      <strong style={{ flex: '1', wordBreak: 'break-word', fontSize: '0.95em' }}>{ad.ad_name}</strong>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', whiteSpace: 'nowrap', fontWeight: 'bold', fontSize: '0.9em' }}>
                        {ad.status === 'Uploading...' && <span>🔄</span>}
                        {ad.status === 'Done' && <span>✅</span>}
                        {ad.status === 'Error' && <span>❌</span>}
                        {ad.status === 'Pending' && <span>⏳</span>}
                        {ad.status}
                      </div>
                    </div>
                    
                    {ad.error && (
                      <div style={{ fontSize: '0.85em', color: '#d32f2f', marginTop: '8px', fontWeight: '500' }}>
                        {ad.error}
                      </div>
                    )}
                    
                    {ad.metaError && (
                      <div style={{ fontSize: '0.75em', color: '#666', marginTop: '4px', whiteSpace: 'pre-wrap', backgroundColor: '#f5f5f5', padding: '6px', borderRadius: '4px' }}>
                        <strong>Meta Error ({ad.stage}):</strong><br/>
                        {JSON.stringify(ad.metaError)}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {records.length > 0 && (
        <div className="card">
          <h2>Recent uploads (this session)</h2>
          <div className="table-responsive">
            <table className="tracker">
              <thead>
                <tr>
                  <th>Ad Name</th><th>Date</th><th>Product</th><th>Format</th>
                  <th>Source</th><th>Status</th><th>Campaign</th><th>Ad set</th><th>Ad ID</th>
                </tr>
              </thead>
              <tbody>
                {records.map((r, i) => (
                  <tr key={i}>
                    <td>{r.ad_name}</td>
                    <td>{r.date || "—"}</td>
                    <td>{r.product || "—"}</td>
                    <td>{r.format}</td>
                    <td>{r.source || "—"}</td>
                    <td>{r.live_status}</td>
                    <td><code>{r.campaign_id}</code></td>
                    <td><code>{r.adset_id}</code></td>
                    <td><code>{r.ad_id}</code></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}
