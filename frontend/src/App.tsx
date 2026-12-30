import { lazy, Suspense, type ReactNode } from "react";
import { createBrowserRouter, RouterProvider } from "react-router";
import { Toaster } from "sonner";
import { AppShell } from "@/components/layout/AppShell";
import { LogoMark } from "@/components/Logo";
import { TooltipProvider } from "@/components/ui/overlay";
import { Skeleton, Spinner } from "@/components/ui/primitives";
import { RealtimeProvider } from "@/lib/realtime";
import { useSession } from "@/lib/session";
import { useTheme } from "@/lib/theme";
import NotFound, { RouteError } from "@/pages/NotFound";
import SignIn from "@/pages/SignIn";

// Pages are split into their own chunks: the charting library only loads on the pages that draw charts.
const Overview = lazy(() => import("@/pages/Overview"));
const Cases = lazy(() => import("@/pages/Cases"));
const Approvals = lazy(() => import("@/pages/Approvals"));
const Tickets = lazy(() => import("@/pages/Tickets"));
const Knowledge = lazy(() => import("@/pages/Knowledge"));
const Analytics = lazy(() => import("@/pages/Analytics"));
const Admin = lazy(() => import("@/pages/Admin"));
const Account = lazy(() => import("@/pages/Account"));

function PageFallback() {
  return (
    <div className="flex-1 space-y-4 p-6">
      <Skeleton className="h-7 w-48" />
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24 rounded-lg" />)}</div>
      <Skeleton className="h-64 rounded-lg" />
    </div>
  );
}

const page = (node: ReactNode) => <Suspense fallback={<PageFallback />}>{node}</Suspense>;

function Splash() {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 bg-bg">
      <LogoMark size={40} />
      <Spinner className="text-fg-subtle" />
    </div>
  );
}

/** Signed out: sign-in, registration and the demo personas. Signed in: the app. Deep links survive sign-in because the URL is untouched. */
function Root() {
  const { me, meLoading } = useSession();
  if (meLoading) return <Splash />;
  if (!me) return <SignIn />;
  return <AppShell />;
}

const router = createBrowserRouter([
  {
    element: <Root />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: page(<Overview />) },
      { path: "cases/:id?", element: page(<Cases />) },
      { path: "approvals", element: page(<Approvals />) },
      { path: "tickets", element: page(<Tickets />) },
      { path: "knowledge", element: page(<Knowledge />) },
      { path: "analytics", element: page(<Analytics />) },
      { path: "admin", element: page(<Admin />) },
      { path: "account", element: page(<Account />) },
      { path: "*", element: <NotFound /> },
    ],
  },
]);

export default function App() {
  const { userId, isPersona } = useSession();
  const { resolved } = useTheme();
  return (
    <RealtimeProvider userId={userId} persona={isPersona}>
      <TooltipProvider delayDuration={300}>
        <RouterProvider router={router} />
        <Toaster theme={resolved} position="bottom-right" closeButton
          toastOptions={{ classNames: { toast: "!bg-surface !border-border !text-fg !shadow-pop !rounded-lg", description: "!text-fg-muted" } }} />
      </TooltipProvider>
    </RealtimeProvider>
  );
}
