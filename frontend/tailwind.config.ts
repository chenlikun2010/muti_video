import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        indigo: {
          50: "#edfafa", 100: "#d2f1f2", 200: "#a9e1e5", 300: "#75c9d0",
          400: "#3ba9b6", 500: "#168899", 600: "#087487", 700: "#0b5d6e",
          800: "#104d5b", 900: "#143f4b", 950: "#092931",
        },
        brand: {
          50: "#edfafa",
          100: "#d2f1f2",
          500: "#168899",
          600: "#087487",
          700: "#0b5d6e",
        },
      },
    },
  },
  plugins: [],
};

export default config;
