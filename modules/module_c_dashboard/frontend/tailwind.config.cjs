/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ['./index.html', './src/**/*.{vue,js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        nanhu: {
          paper: '#f4f7f6',
          ivory: '#ffffff',
          mist: '#e9f5f0',
          celadon: '#d3e5df',
          border: '#e1e8e6',
          jade: '#08685c',
          'jade-deep': '#0c413e',
          'jade-mid': '#065148',
          'jade-soft': '#08685c',
          gold: '#c49a52',
          'gold-light': '#f8db9b',
          'gold-dark': '#906017',
          'gold-wash': '#f9ebc9',
          cinnabar: '#b84638',
          'cinnabar-wash': '#fdf2f0',
          ink: '#1a3335',
          'ink-muted': '#617578',
          'ink-subtle': '#7b8e90'
        },
        brand: {
          gold: '#c49a52',
          'gold-dark': '#906017',
          navy: '#0c413e',
          slate: '#08685c'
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
