import { createContext, useContext } from "react";

export interface ShellApi {
  openNewCase: (text?: string) => void;
  openPalette: () => void;
  openMobileNav: () => void;
}

export const ShellContext = createContext<ShellApi>({
  openNewCase: () => {},
  openPalette: () => {},
  openMobileNav: () => {},
});

export const useShell = () => useContext(ShellContext);
