import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, cameraAuthorized } from '../api';

// Browser media permissions are granted only after the user presses Start.
export const LocalCamera: React.FC<{ locked: boolean }> = ({ locked }) => {
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const requestId = useRef(0);
  const analysisRunning = useRef(false);
  const lockedRef = useRef(locked);
  lockedRef.current = locked;
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState('');
  const [role, setRole] = useState('user');
  const [resolution, setResolution] = useState('640x480');
  const [fps, setFps] = useState(15);
  const [active, setActive] = useState(false);
  const [requesting, setRequesting] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [status, setStatus] = useState('Camera off. No frames are saved or sent.');
  const [snapshot, setSnapshot] = useState<string | null>(null);

  const stop = useCallback(() => {
    requestId.current += 1;
    if (analysisRunning.current) {
      analysisRunning.current = false;
      void api('/api/stop', {}).catch(() => {});
    }
    setAnalyzing(false);
    stream.current?.getTracks().forEach(track => track.stop());
    stream.current = null;
    if (video.current) video.current.srcObject = null;
    setActive(false);
    setRequesting(false);
    setSnapshot(null);
    setStatus('Camera off. No frames are saved or sent.');
  }, []);

  useEffect(() => {
    if (locked) stop();
  }, [locked, stop]);
  useEffect(() => () => {
    requestId.current += 1;
    if (analysisRunning.current) void api('/api/stop', {}).catch(() => {});
    analysisRunning.current = false;
    stream.current?.getTracks().forEach(track => track.stop());
    stream.current = null;
  }, []);
  useEffect(() => {
    const emergencyStop = (event: KeyboardEvent) => {
      if (event.key === 'Escape') stop();
    };
    window.addEventListener('keydown', emergencyStop);
    return () => window.removeEventListener('keydown', emergencyStop);
  }, [stop]);
  useEffect(() => {
    if (!active && !requesting) return;
    let cancelled = false;
    let checking = false;
    const check = async () => {
      if (checking) return;
      checking = true;
      try {
        if (!cancelled && !(await cameraAuthorized())) stop();
      } catch {
        if (!cancelled) stop(); // No authenticated backend state: fail closed.
      } finally {
        checking = false;
      }
    };
    const timer = window.setInterval(check, 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [active, requesting, stop]);

  const start = async () => {
    if (locked || !navigator.mediaDevices?.getUserMedia) {
      setStatus(locked ? 'Lockdown blocks camera activation.' : 'Camera access is unavailable in this browser.');
      return;
    }
    stop();
    const currentRequest = requestId.current;
    setRequesting(true);
    setStatus('Waiting for browser camera permission…');
    try {
      if (!(await cameraAuthorized()) || lockedRef.current) {
        stop();
        setStatus('Lockdown blocks camera activation.');
        return;
      }
      if (currentRequest !== requestId.current) return;
      const [width, height] = resolution.split('x').map(Number);
      const media = await navigator.mediaDevices.getUserMedia({ audio: false, video: {
        ...(deviceId ? { deviceId: { exact: deviceId } } : {}), width: { ideal: width }, height: { ideal: height }, frameRate: { ideal: fps, max: fps },
      } });
      if (lockedRef.current || currentRequest !== requestId.current) {
        media.getTracks().forEach(track => track.stop());
        return;
      }
      let authorized: boolean;
      try { authorized = await cameraAuthorized(); }
      catch {
        media.getTracks().forEach(track => track.stop());
        throw new Error('Backend authorization unavailable');
      }
      if (!authorized || lockedRef.current || currentRequest !== requestId.current) {
        media.getTracks().forEach(track => track.stop());
        if (!authorized) stop();
        return;
      }
      stream.current = media;
      if (video.current) video.current.srcObject = media;
      setActive(true);
      setRequesting(false);
      setStatus('LOCAL CAMERA ACTIVE. Browser preview only; use Stop to disconnect.');
      media.getVideoTracks().forEach(track => track.addEventListener('ended', stop, { once: true }));
      try {
        const available = await navigator.mediaDevices.enumerateDevices();
        if (currentRequest === requestId.current)
          setDevices(available.filter(item => item.kind === 'videoinput'));
      } catch { /* A failed device listing does not turn off an authorized preview. */ }
    } catch (error) {
      if (currentRequest !== requestId.current) return;
      stop();
      setStatus(error instanceof Error && error.message.startsWith('Camera authorization')
        ? error.message : error instanceof Error ? `Camera unavailable: ${error.name}` : 'Camera unavailable.');
    }
  };

  const analyzeText = async () => {
    if (!stream.current || !video.current || !video.current.videoWidth || analyzing || lockedRef.current) {
      setStatus('Wait for an authorized live frame before local OCR.');
      return;
    }
    const canvas = document.createElement('canvas');
    canvas.width = Math.min(video.current.videoWidth, 1280);
    canvas.height = Math.round(canvas.width * video.current.videoHeight / video.current.videoWidth);
    canvas.getContext('2d')?.drawImage(video.current, 0, 0, canvas.width, canvas.height);
    const encoded = canvas.toDataURL('image/jpeg', 0.8).split(',')[1];
    if (!encoded || encoded.length > 1400000) {
      setStatus('Frame is too large for local OCR. Select a lower resolution.');
      return;
    }
    const request = requestId.current;
    analysisRunning.current = true;
    setAnalyzing(true);
    setStatus('Analyzing this frame locally with Tesseract…');
    try {
      const result = await api<{ text: string }>('/api/vision/ocr', { action: 'ocr', image_base64: encoded });
      if (request === requestId.current) setStatus(result.text ? 'Local OCR complete. Unverified text is shown in Intelligence Canvas.' : 'Local OCR found no text.');
    } catch (error) {
      if (request === requestId.current) setStatus(error instanceof Error ? error.message : 'Local OCR failed.');
    } finally {
      if (request === requestId.current) {
        analysisRunning.current = false;
        setAnalyzing(false);
      }
    }
  };

  const capture = () => {
    if (!video.current || !stream.current || video.current.videoWidth === 0) return;
    const canvas = document.createElement('canvas');
    canvas.width = Math.min(video.current.videoWidth, 1280);
    canvas.height = Math.round(canvas.width * video.current.videoHeight / video.current.videoWidth);
    canvas.getContext('2d')?.drawImage(video.current, 0, 0, canvas.width, canvas.height);
    setSnapshot(canvas.toDataURL('image/png'));
    setStatus('One frame captured in browser memory. Stop clears it.');
  };

  return <section className="cc-card" aria-label="Local camera preview">
    <h3>Local Camera Preview</h3>
    <p className="cc-hint">Permission is requested only when you start. Preview stays in this browser. Analyze text transfers one chosen frame to the local Jarvis process for optional Tesseract OCR; no cloud or network camera connection is used.</p>
    <div className="cc-row" style={{ flexWrap: 'wrap' }}>
      <label>Role <select aria-label="Camera role" value={role} onChange={e => setRole(e.target.value)} disabled={active}>
        <option value="user">User facing</option><option value="workbench">Workbench</option>
      </select></label>
      <label>Device <select aria-label="Camera device" value={deviceId} onChange={e => setDeviceId(e.target.value)} disabled={active}>
        <option value="">Browser default</option>{devices.map(d => <option key={d.deviceId} value={d.deviceId}>{d.label || 'Authorized camera'}</option>)}
      </select></label>
      <label>Resolution <select aria-label="Camera resolution" value={resolution} onChange={e => setResolution(e.target.value)} disabled={active}>
        <option>640x480</option><option>1280x720</option>
      </select></label>
      <label>Frames per second <select aria-label="Camera frame rate" value={fps} onChange={e => setFps(Number(e.target.value))} disabled={active}>
        <option value={10}>10</option><option value={15}>15</option><option value={30}>30</option>
      </select></label>
      <button type="button" onClick={start} disabled={active || requesting || locked}>Start camera</button>
      <button type="button" onClick={stop} disabled={!active && !requesting}>Stop camera</button>
      <button type="button" onClick={capture} disabled={!active}>Capture frame</button>
      <button type="button" onClick={analyzeText} disabled={!active || analyzing || locked}>Analyze text locally</button>
    </div>
    <p role="status" aria-live="polite">{active && <span className="cc-badge live">CAMERA ON · {role}</span>} {status}</p>
    <video ref={video} autoPlay muted playsInline aria-label="Local camera live preview" style={{ display: active ? 'block' : 'none', maxWidth: '100%', maxHeight: 380 }} />
    {snapshot && <img src={snapshot} alt="Temporary captured frame from local camera" style={{ maxWidth: '100%', maxHeight: 240 }} />}
  </section>;
};
