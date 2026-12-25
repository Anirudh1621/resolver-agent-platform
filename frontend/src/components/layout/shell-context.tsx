import { createContext, useContext } from "react";

export interface ShellApi {
  openNewCase: (text?: string) => void;
  /** False in the read-only public demo, where raising a request is refused by the server. */
  canCreate: boolean;
  openPalette: () => void;
  openMobileNav: () => void;
}

export const ShellContext = createContext<ShellApi>({
  openNewCase: () => {},
  canCreate: true,
  openPalette: () => {},
  openMobileNav: () => {},
});

export const useShell = () => useContext(ShellContext);
