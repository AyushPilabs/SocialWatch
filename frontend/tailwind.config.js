/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        vault: {
          bg: '#090d16',
          card: '#121826',
          border: '#1f2937',
        },
      },
    },
  },
  plugins: [],
}
