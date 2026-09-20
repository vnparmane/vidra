'use client';
import Link from "next/link";
import { usePathname } from "next/navigation";

export function Sidebar() {
  const pathname = usePathname();
  const isActive = (path: string) => pathname.startsWith(path);

  const linkClass = (path: string) => `flex items-center gap-3 px-3 py-2 rounded-lg text-sm transition-colors ${
    isActive(path) ? 'bg-primary-container text-on-primary-container font-semibold' : 'text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface'
  }`;

  return (
    <aside className="fixed left-0 top-14 bottom-0 w-64 bg-surface-container-low z-40 flex flex-col justify-between py-4 border-r border-outline-variant/30">
      <div className="flex flex-col gap-6 px-3">
        <div className="flex flex-col gap-1">
          <span className="px-3 py-1 text-[10px] text-outline tracking-wider uppercase font-semibold">Workflows</span>
          <Link href="/search" className={linkClass('/search')}>
            <span className="material-symbols-outlined text-[18px]">travel_explore</span>
            <span>Search & Discovery</span>
          </Link>
          <Link href="/review" className={linkClass('/review')}>
            <span className="material-symbols-outlined text-[18px]">fact_check</span>
            <span>Review Queue</span>
          </Link>
          <Link href="/lineage" className={linkClass('/lineage')}>
            <span className="material-symbols-outlined text-[18px]">schema</span>
            <span>Lineage & Provenance</span>
          </Link>
        </div>
        <div className="flex flex-col gap-1">
          <span className="px-3 py-1 text-[10px] text-outline tracking-wider uppercase font-semibold">Pipeline & Data</span>
          <Link href="/catalog" className={linkClass('/catalog')}>
            <span className="material-symbols-outlined text-[18px]">layers</span>
            <span>Catalog & Ingestion</span>
          </Link>
          <Link href="/jobs" className={linkClass('/jobs')}>
            <span className="material-symbols-outlined text-[18px]">sync_saved_locally</span>
            <span>Processing Jobs</span>
          </Link>
        </div>
      </div>
    </aside>
  );
}