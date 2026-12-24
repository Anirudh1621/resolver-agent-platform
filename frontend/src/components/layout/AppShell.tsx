import * as DialogPrimitive from "@radix-ui/react-dialog";
import { useEffect, useMemo, useState } from "react";
import { Outlet, useLocation } from "react-router";
import { CommandPalette } from "@/components/CommandPalette";
import { NewCaseDialog } from "@/components/NewCaseDialog";
import { ShellContext, type ShellApi } from "./shell-context";
import { Sidebar } from "./Sidebar";

const COLLAPSE_KEY = "resolver.sidebar.collapsed";

export function AppShell() {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(COLLAPSE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [palette, setPalette] = useState(false);
  const [newCase, setNewCase] = useState<{ open: boolean; text: string }>({ open: false, text: "" });
  const [mobileNav, setMobileNav] = useState(false);
  const location = useLocation();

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
    setCollapsed((c) => {
      try {
        localStorage.setItem(COLLAPSE_KEY, c ? "0" : "1");
      } catch {
        /* ignore */
      }
      return !c;
    });
  };

  const api = useMemo<ShellApi>(() => ({
    openNewCase: (text = "") => setNewCase({ open: true, text }),
    openPalette: () => setPalette(true),
    openMobileNav: () => setMobileNav(true),
  }), []);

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
          <Outlet />
        </main>
      </div>
      <CommandPalette open={palette} onOpenChange={setPalette} onNewCase={() => setNewCase({ open: true, text: "" })} />
      <NewCaseDialog open={newCase.open} initialText={newCase.text} onOpenChange={(o) => setNewCase((s) => ({ ...s, open: o }))} />
    </ShellContext.Provider>
  );
}
