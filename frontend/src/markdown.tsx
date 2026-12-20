// Minimal, safe Markdown subset for CoWorker answers: headings, bullet lists, block quotes, **bold**, *italic*,
// and [C1] citation markers rendered as links. No HTML is ever interpreted (text nodes only).
import type { ReactNode } from "react";

function inline(text: string, onCite: (id: string) => void): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|\*[^*]+\*|\[C\d+\])/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    if (t.startsWith("**")) out.push(<strong key={k++}>{t.slice(2, -2)}</strong>);
    else if (t.startsWith("[C")) {
      const id = t.slice(1, -1);
      out.push(
        <button key={k++} type="button" className="cite" onClick={() => onCite(id)} aria-label={`Source ${id}`}>
          {id}
        </button>,
      );
    } else out.push(<em key={k++}>{t.slice(1, -1)}</em>);
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ text, onCite }: { text: string; onCite: (id: string) => void }) {
  const blocks: ReactNode[] = [];
  let list: ReactNode[] = [];
  const flush = () => {
    if (list.length) blocks.push(<ul key={`l${blocks.length}`}>{list}</ul>);
    list = [];
  };
  text.split("\n").forEach((line, i) => {
    if (/^\s*-\s+/.test(line)) {
      list.push(<li key={i}>{inline(line.replace(/^\s*-\s+/, ""), onCite)}</li>);
      return;
    }
    flush();
    if (/^\s*>\s?/.test(line)) blocks.push(<blockquote key={i}>{inline(line.replace(/^\s*>\s?/, ""), onCite)}</blockquote>);
    else if (line.startsWith("## ")) blocks.push(<h3 key={i}>{inline(line.slice(3), onCite)}</h3>);
    else if (line.trim()) blocks.push(<p key={i}>{inline(line, onCite)}</p>);
  });
  flush();
  return <div className="md">{blocks}</div>;
}
