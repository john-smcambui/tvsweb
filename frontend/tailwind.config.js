// Paleta "sala de rack" (a mesma do Parque e do hub): as classes do app continuam as do Tailwind, os valores é que mudam.
module.exports = {
  content: ["./index.html", "./app.js"],
  theme: {
    extend: {
      colors: {
        slate: { 50: "#e3e5e7", 100: "#dfe1e4", 200: "#cfd3d6", 300: "#cfd3d6", 400: "#656c73", 500: "#5a6168",
                 600: "#4a5056", 700: "#34383c", 800: "#25282b", 900: "#1d2023", 950: "#141618" },
        emerald: { 50: "#e6f2ea", 100: "#d9ecdf", 500: "#23944b", 600: "#23944b", 700: "#1c7a3d" },
        red: { 50: "#f8e7e5", 100: "#f4dcd9", 500: "#d03b2f", 600: "#d03b2f", 700: "#ad2f25" },
        amber: { 50: "#f7efdd", 100: "#f4e8cf", 500: "#c2860c", 600: "#a87409", 700: "#8a5f06" },
        blue: { 100: "#dbe6f5", 200: "#c4d7f0", 600: "#1f64c8" },
      },
      fontFamily: { sans: ['"Barlow"', "-apple-system", '"Segoe UI"', "Roboto", "Arial", "sans-serif"],
                    mono: ['"Plex Mono"', "ui-monospace", "Consolas", "monospace"] },
      borderRadius: { lg: "4px", xl: "4px", "2xl": "4px" },
      boxShadow: { DEFAULT: "0 0 0 1px #cfd3d6" },      // cartão do Parque: chapa com contorno, sem sombra
    },
  },
  plugins: [],
};
