/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        navy: { DEFAULT: "#0B1F4D", 800: "#13296A", 700: "#1C3580", 50: "#EEF2FA" },
        gblue: { DEFAULT: "#1A73E8", dark: "#1557B0", light: "#E8F0FE" },
      },
      fontFamily: { sans: ["Inter", "system-ui", "Segoe UI", "Roboto", "Noto Sans", "sans-serif"] },
      keyframes: {
        ripple: { "0%": { transform: "scale(1)", opacity: "0.55" }, "100%": { transform: "scale(1.7)", opacity: "0" } },
      },
      animation: { ripple: "ripple 1.4s ease-out infinite" },
    },
  },
  plugins: [],
};
