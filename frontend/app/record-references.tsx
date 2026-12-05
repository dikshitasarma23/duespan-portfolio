export function RecordReferences({ entries }: { entries: [label: string, value: string][] }) {
  return <details className="record-references">
    <summary>Record references</summary>
    <dl className="record">{entries.map(([name, value]) => <div key={name}>
      <dt>{name}</dt><dd><code>{value}</code></dd>
    </div>)}</dl>
  </details>;
}
