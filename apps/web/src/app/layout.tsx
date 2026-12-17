import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Pacteus",
  description: "Local-first AI personal companion and life-management desktop application",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="antialiased h-screen w-screen overflow-hidden select-none">{children}</body>
    </html>
  );
}
