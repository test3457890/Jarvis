import React, { useEffect, useRef, useState } from 'react';
import { readCanvas, readRetention, saveCanvas, validateVisualEvent, type Retention, type VisualEvent } from '../visualEvents';

export const IntelligenceCanvas: React.FC<{ incoming: unknown[] }> = ({ incoming }) => {
  const [cards, setCards] = useState<VisualEvent[]>(() => readCanvas(window.localStorage));
  const [retention, setRetention] = useState<Retention>(() => readRetention(window.localStorage));
  const seen = useRef(new Set<string>());
  const [notice, setNotice] = useState('');
  useEffect(() => {
    const fresh: VisualEvent[] = [];
    for (const value of incoming) {
      const item = validateVisualEvent(value);
      if (item && !seen.current.has(item.id)) {
        seen.current.add(item.id);
        fresh.push(item);
      }
    }
    if (!fresh.length) return;
    if (seen.current.size > 200) seen.current = new Set(incoming.slice(-80).map(x => String((x as { id?: unknown })?.id)));
    setCards(previous => {
      const added = new Set(fresh.map(item => item.id));
      return [...fresh.reverse(), ...previous.filter(card => !added.has(card.id))].slice(0, 40);
    });
  }, [incoming]);
  useEffect(() => {
    try { saveCanvas(window.localStorage, cards, retention); }
    catch { setNotice('Browser storage unavailable. Cards remain in memory for this session.'); }
  }, [cards, retention]);

  const move = (index: number, offset: number) => setCards(previous => {
    const next = [...previous];
    const target = index + offset;
    if (target < 0 || target >= next.length) return previous;
    [next[index], next[target]] = [next[target], next[index]];
    return next;
  });
  const detach = (card: VisualEvent) => {
    const popup = window.open('', '_blank', 'width=580,height=480');
    if (!popup) { setNotice('Allow popups to detach this card.'); return; }
    popup.opener = null;
    const doc = popup.document;
    doc.title = `JARVIS card: ${card.title}`;
    doc.body.style.cssText = 'background:#0b1424;color:#e6f3ff;font:16px system-ui;padding:24px;';
    const heading = doc.createElement('h1');
    heading.textContent = card.title;
    doc.body.append(heading);
    const label = doc.createElement('p');
    label.textContent = card.provenance;
    doc.body.append(label);
    if (card.kind === 'summary' || card.kind === 'source' || card.kind === 'observation') {
      const paragraph = doc.createElement('p');
      paragraph.textContent = card.text;
      doc.body.append(paragraph);
    }
    if (card.kind === 'source') {
      const link = doc.createElement('a');
      link.textContent = 'Open source';
      link.href = card.url;
      link.rel = 'noopener noreferrer';
      doc.body.append(link);
    }
    if (card.kind === 'progress') {
      const progress = doc.createElement('progress');
      progress.max = 100; progress.value = card.value;
      doc.body.append(progress, doc.createTextNode(` ${card.value}%`));
    }
    if (card.kind === 'comparison') {
      const table = doc.createElement('table');
      const header = doc.createElement('tr');
      card.columns.forEach(value => { const cell = doc.createElement('th'); cell.textContent = value; header.append(cell); });
      table.append(header);
      card.rows.forEach(row => { const line = doc.createElement('tr'); row.forEach(value => {
        const cell = doc.createElement('td'); cell.textContent = value; line.append(cell);
      }); table.append(line); });
      doc.body.append(table);
    }
  };

  const exportJson = () => {
    const blob = new Blob([JSON.stringify({ version: 2, cards }, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'jarvis-intelligence-canvas.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return <section className="cc-canvas" aria-label="Intelligence Canvas">
    <div className="cc-row cc-canvas-toolbar">
      <div><h2>Intelligence Canvas</h2><p className="cc-hint">Cards stay in memory unless you explicitly enable browser storage. Assistant replies are generated text, not verified evidence.</p></div>
      <label>Keep cards <select aria-label="Canvas retention" value={retention} onChange={e => setRetention(e.target.value as Retention)}>
        <option value="off">This session only</option><option value="1d">1 day in this browser</option><option value="7d">7 days in this browser</option>
      </select></label>
      <button type="button" onClick={exportJson}>Export JSON</button>
      <button type="button" onClick={() => setCards([])} disabled={!cards.length}>Clear canvas</button>
    </div>
    {retention !== 'off' && <p className="cc-hint" role="status">Browser storage is on. Do not keep confidential content here. Change to “This session only” to delete saved cards.</p>}
    {notice && <p role="status">{notice}</p>}
    {!cards.length && <div className="cc-card">Assistant replies and supported visual events appear here when available.</div>}
    <div className="cc-canvas-grid">
      {cards.map((card, index) => <article className="cc-card" key={card.id}>
        <div className="cc-row" style={{ justifyContent: 'space-between' }}>
          <strong>{card.title}</strong><span className="cc-badge">{card.provenance}</span>
        </div>
        {card.kind === 'summary' && <p>{card.text} <span className="cc-hint">— {card.assistant.toUpperCase()}</span></p>}
        {card.kind === 'observation' && <p>{card.text}</p>}
        {card.kind === 'source' && <p>{card.text} <a href={card.url} target="_blank" rel="noopener noreferrer">Open source</a></p>}
        {card.kind === 'progress' && <div><progress value={card.value} max={100} aria-label={card.title} /> {card.value}%</div>}
        {card.kind === 'comparison' && <div className="cc-canvas-overflow"><table className="cc-table"><thead><tr>{card.columns.map((c, i) => <th key={i}>{c}</th>)}</tr></thead><tbody>{card.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>}
        <div className="cc-row cc-canvas-controls">
          <button type="button" aria-label={`Move ${card.title} earlier`} disabled={index === 0} onClick={() => move(index, -1)}>↑</button>
          <button type="button" aria-label={`Move ${card.title} later`} disabled={index === cards.length - 1} onClick={() => move(index, 1)}>↓</button>
          <button type="button" aria-label={`Detach ${card.title}`} onClick={() => detach(card)}>Detach</button>
          <button type="button" aria-label={`Remove ${card.title}`} onClick={() => setCards(previous => previous.filter(c => c.id !== card.id))}>Remove</button>
        </div>
      </article>)}
    </div>
  </section>;
};
