/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ['./index.html', './src/**/*.{vue,js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        nanhu: {
          paper: '#f4f6f5',
          ivory: '#fcfbf8',
          mist: '#edf4f1',
          celadon: '#d8e4dc',
          border: '#dfe6e2',
          jade: '#123e39',
          'jade-deep': '#0c302d',
          'jade-mid': '#1b514a',
          'jade-soft': '#316b60',
          gold: '#c49a52',
          'gold-light': '#eed098',
          'gold-dark': '#876123',
          'gold-wash': '#f6eedc',
          cinnabar: '#c93e32',
          'cinnabar-wash': '#fdf1ef',
          ink: '#1a312e',
          'ink-muted': '#506661',
          'ink-subtle': '#647570'
        },
        brand: {
          gold: '#c49a52',
          'gold-dark': '#876123',
          navy: '#123e39',
          slate: '#1b514a'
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
