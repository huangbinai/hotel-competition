/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ['./index.html', './src/**/*.{vue,js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        nanhu: {
          paper: '#f6f3ec',
          ivory: '#fbf9f4',
          mist: '#eef2ec',
          celadon: '#d8e4dc',
          border: '#e4ddd0',
          jade: '#16312a',
          'jade-deep': '#0e221c',
          'jade-mid': '#234a3f',
          'jade-soft': '#3f6d5e',
          gold: '#c49a52',
          'gold-light': '#dfbe80',
          'gold-dark': '#967032',
          'gold-wash': '#f6eedc',
          cinnabar: '#b9382c',
          'cinnabar-wash': '#fdf1ef',
          ink: '#1b2622',
          'ink-muted': '#556660',
          'ink-subtle': '#7d8c86'
        },
        brand: {
          gold: '#c49a52',
          'gold-dark': '#967032',
          navy: '#16312a',
          slate: '#234a3f'
        }
      },
      fontFamily: {
        sans: [
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          '"Noto Sans CJK SC"',
          'system-ui',
          '-apple-system',
          'BlinkMacSystemFont',
          '"Segoe UI"',
          'sans-serif'
        ],
        serif: [
          '"Songti SC"',
          '"STSong"',
          '"Noto Serif SC"',
          '"Source Han Serif CN"',
          '"SimSun"',
          'Georgia',
          'serif'
        ],
        brush: ['"NanhuBrush"', '"Songti SC"', '"STSong"', 'serif']
      }
    }
  },
  plugins: []
}
