import type { Metadata } from "next";
import "@fontsource/instrument-sans/latin-600.css";
import "@fontsource/ibm-plex-sans/latin-400.css";
import "@fontsource/ibm-plex-sans/latin-600.css";
import "./styles.css";
import "./statement.css";

export const metadata: Metadata = {
  title: "Duespan",
  description: "Duespan synthetic lending workspace",
};

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en-IN"><body>{children}</body></html>;
}
