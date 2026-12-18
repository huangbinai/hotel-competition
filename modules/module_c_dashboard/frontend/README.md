# 店长看板与大堂公屏

在本目录执行 `npm ci` 安装依赖，`npm test` 运行离线组件回归，`npm run build` 做类型检查并生成 `dist/`。

## 大堂评价入口

公屏默认使用 `src/assets/ctrip-hotel.png`，编码内容为 `https://m.ctrip.com/html5/hotel/hoteldetail/133531790.html`。这是嘉兴南湖雷迪森酒店的携程移动详情页，可查看酒店与住客点评。提交评价需在原预订平台找到本人订单。

获得酒店确认的专用评价二维码后，可将 PNG 放入 `src/assets/qr/`，按平台命名为 `ctrip.png`、`meituan.png` 或 `dianping.png`，重新构建并部署。只放可公开展示且经过扫码核对的图片，不要放含个人订单或登录信息的码。图片已排除出 Git，构建机需单独配置。

携程专用码优先于详情页码。其余平台没有配置或加载失败时自动隐藏。大屏渲染二维码无需连接第三方图床，扫码访问平台仍需网络。
