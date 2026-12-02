import { Skeleton } from "@/components/ui/skeleton";

/** The loading placeholder for the feed: alternating assistant/user bubble shapes (design-system §7.1). */
export function FeedSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading messages" className="flex flex-col gap-4">
      {Array.from({ length: rows }).map((_, index) => (
        <div key={index} className={index % 2 === 0 ? "flex flex-col items-start gap-1" : "flex flex-col items-end gap-1"}>
          <Skeleton className={index % 2 === 0 ? "h-14 w-3/5 rounded-lg" : "h-10 w-2/5 rounded-lg"} />
          <Skeleton className="h-3 w-16" />
        </div>
      ))}
    </div>
  );
}
