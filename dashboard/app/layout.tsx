import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "İnceleme kuyruğu | CommerceFlow",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="tr">
      <body>{children}</body>
    </html>
  );
}
