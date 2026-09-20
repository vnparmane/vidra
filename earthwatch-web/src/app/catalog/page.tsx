'use client';
import { useEarthWatchData } from '@/lib/hooks';

export default function CatalogPage() {
  const { data: sitesData } = useEarthWatchData('/api/sites');

  return (
    <div className="flex flex-col w-full h-[calc(100vh-3.5rem)] p-4 gap-4 overflow-hidden">
      <header className="bg-surface-container-low p-4 rounded border border-outline-variant/20">
        <h1 className="text-lg font-bold uppercase">Catalog & Sites</h1>
      </header>
      <div className="flex-1 bg-surface-container-low rounded border border-outline-variant/20 p-4 overflow-y-auto grid grid-cols-3 gap-3">
        {sitesData?.map((site: any) => (
          <div key={site.site_id} className="p-3 bg-surface-container rounded border border-outline-variant/30">
            <div className="font-semibold">{site.name}</div>
            <div className="text-xs text-outline font-mono mt-1">{site.site_id}</div>
          </div>
        ))}
      </div>
    </div>
  );
}