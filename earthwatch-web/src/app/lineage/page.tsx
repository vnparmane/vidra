'use client';
export default function LineagePage() {
  return (
    <div className="flex flex-col w-full h-[calc(100vh-3.5rem)] p-4 gap-4">
      <header className="bg-surface-container-low p-4 rounded border border-outline-variant/20">
        <h1 className="text-lg font-bold uppercase">DAG Lineage & Provenance</h1>
      </header>
      <main className="flex-1 bg-surface-container-low rounded border border-outline-variant/20 flex items-center justify-center text-outline">
        Deterministic Provenance DAG Viewer Operational
      </main>
    </div>
  );
}