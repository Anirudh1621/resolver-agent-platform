import { Compass, RotateCw, TriangleAlert } from "lucide-react";
import { isRouteErrorResponse, Link, useRouteError } from "react-router";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/primitives";
import { useDocumentTitle } from "@/lib/hooks";

export default function NotFound() {
  useDocumentTitle("Not found");
  return (
    <>
      <PageHeader title="Not found" />
      <EmptyState className="flex-1" icon={<Compass />} title="This page doesn't exist"
        description="The link may be outdated, or the page was moved."
        action={<Button asChild variant="primary" size="sm"><Link to="/">Go to overview</Link></Button>} />
    </>
  );
}

/** Shown when a page throws while rendering, so one broken view never blanks the whole app. */
export function RouteError() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error) ? `${error.status} ${error.statusText}` : error instanceof Error ? error.message : "Unknown error";
  return (
    <div className="flex h-full items-center justify-center bg-bg p-6">
      <EmptyState icon={<TriangleAlert />} title="Something went wrong on this page"
        description={`${message}. Your data is safe: the server keeps every case and action.`}
        action={<div className="flex gap-2">
          <Button size="sm" onClick={() => window.location.reload()}><RotateCw /> Reload</Button>
          <Button asChild size="sm" variant="primary"><a href="/">Go to overview</a></Button>
        </div>} />
    </div>
  );
}
