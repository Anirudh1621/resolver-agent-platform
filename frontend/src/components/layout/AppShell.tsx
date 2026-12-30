import { toast } from "sonner";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { useEffect, useMemo, useState } from "react";
import { Outlet, useLocation } from "react-router";
import { CommandPalette } from "@/components/CommandPalette";
import { NewCaseDialog } from "@/components/NewCaseDialog";
import { useMediaQuery, usePublicMode } from "@/lib/hooks";
import { useSession } from "@/lib/session";
import { ShellContext, type ShellApi } from "./shell-context";
import { Sidebar } from "./Sidebar";

const COLLAPSE_KEY = "resolver.sidebar.collapsed";

export function AppShell() {
  // null until the person toggles the sidebar: then their choice is kept and always wins.
  const [saved, setSaved] = useState<boolean | null>(() => {
    try {
      const v = localStorage.getItem(COLLAPSE_KEY);
      return v === null ? null : v === "1";
    } catch {
      return null;
    }
  });
  const [palette, setPalette] = useState(false);
  const [newCase, setNewCase] = useState<{ open: boolean; text: string }>({ open: false, text: "" });
  const [mobileNav, setMobileNav] = useState(false);
  const location = useLocation();
  const publicMode = usePublicMode();
  // On the public demo guests only look; a registered (temporary) account may save its own requests, with the agent off.
  const { isPersona } = useSession();
  const readOnly = publicMode && isPersona;
  // Without a saved choice, an open case on a laptop-width screen gets the room of the sidebar for its conversation.
  const roomy = useMediaQuery("(min-width: 1600px)");
  const collapsed = saved ?? (!roomy && /^\/cases\/\d+/.test(location.pathname));

  useEffect(() => setMobileNav(false), [location.pathname]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const toggle = () => {
    const next = !collapsed;
    try {
      localStorage.setItem(COLLAPSE_KEY, next ? "1" : "0");
    } catch {
      /* ignore */
    }
    setSaved(next);
  };

  const api = useMemo<ShellApi>(() => ({
    openNewCase: (text = "") => {
      if (readOnly) { toast.info("Guests cannot raise requests on this public demo", { description: "Create a temporary account, or run Resolver locally." }); return; }
      setNewCase({ open: true, text });
    },
    canCreate: !readOnly,
    openPalette: () => setPalette(true),
    openMobileNav: () => setMobileNav(true),
  }), [readOnly]);

  return (
    <ShellContext.Provider value={api}>
      <div className="flex h-full overflow-hidden">
        <div className="hidden md:block">
          <Sidebar collapsed={collapsed} onToggle={toggle} />
        </div>
        <DialogPrimitive.Root open={mobileNav} onOpenChange={setMobileNav}>
          <DialogPrimitive.Portal>
            <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/40 animate-fade-in md:hidden" />
            <DialogPrimitive.Content className="fixed inset-y-0 left-0 z-50 shadow-pop animate-fade-in md:hidden">
              <DialogPrimitive.Title className="sr-only">Navigation</DialogPrimitive.Title>
              <DialogPrimitive.Description className="sr-only">Main navigation</DialogPrimitive.Description>
              <Sidebar collapsed={false} mobile onNavigate={() => setMobileNav(false)} />
            </DialogPrimitive.Content>
          </DialogPrimitive.Portal>
        </DialogPrimitive.Root>
        <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
          {publicMode && (
            <div role="status" className="shrink-0 border-b border-warning/30 bg-warning/[0.08] px-4 py-1.5 text-center text-xs text-fg">
              {readOnly ? <>
                <span className="font-medium">Public demo, guest view</span>
                <span className="hidden sm:inline">: read-only, with labelled synthetic examples. The AI agent and code execution are switched off. Run Resolver locally for the full workflow.</span>
                <span className="sm:hidden">: read-only examples, the AI agent is off.</span>
              </> : <>
                <span className="font-medium">Public demo: the AI agent is switched off</span>
                <span className="hidden sm:inline">. Your requests are saved to a temporary account, deleted when the server restarts, and are not investigated.</span>
                <span className="sm:hidden">. Requests are saved, not investigated.</span>
              </>}
            </div>
          )}
          <Outlet />
        </main>
      </div>
      <CommandPalette open={palette} onOpenChange={setPalette} onNewCase={() => api.openNewCase()} />
      <NewCaseDialog open={newCase.open} initialText={newCase.text} onOpenChange={(o) => setNewCase((s) => ({ ...s, open: o }))} />
    </ShellContext.Provider>
  );
}
