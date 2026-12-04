import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 生产托管打包不生成浏览器 SourceMap，防止通过浏览器 DevTools 还原前端源码
  productionBrowserSourceMaps: false,
  output: process.env.NEXT_STANDALONE_BUILD === "1" ? "standalone" : undefined,
  images: {
    unoptimized: true,
  },
};

export default nextConfig;
