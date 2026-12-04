import type { Metadata } from "next";
import "./globals.css";
import { AuthGuard } from "@/components/AuthGuard";

export const metadata: Metadata = {
  title: "AI 电商视频工厂 | 抖音 · TikTok 低成本批量制作系统",
  description: "基于 Nano Banana 2.1 + Omni Flash 1.2 + 本地 FFmpeg 混剪的电商 AI 视频批量制作工作台",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN">
      <body className="antialiased">
        <AuthGuard>{children}</AuthGuard>
      </body>
    </html>
  );
}
