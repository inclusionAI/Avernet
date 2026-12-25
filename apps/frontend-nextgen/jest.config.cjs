// Jest 配置。测试默认 node 环境；需要 DOM 的用例在文件顶部加 `/** @jest-environment jsdom */`。
const transform = {
  '^.+\\.(ts|tsx|js|jsx)$': [
    'babel-jest',
    { presets: ['@umijs/babel-preset-umi'], plugins: ['@babel/plugin-transform-modules-commonjs'] },
  ],
};

const moduleNameMapper = {
  '^react$': '<rootDir>/node_modules/react',
  '^react-dom$': '<rootDir>/node_modules/react-dom',
  '^react-dom/(.*)$': '<rootDir>/node_modules/react-dom/$1',
  '^@task-panel-test/(.*)$': '<rootDir>/assets/task-panel/src/$1',
  // 位图资源（品牌 logo 等）jest 桩：必须放在 `^@/` 之前，让 .png import 在路径改写前先行命中，
  // 否则先经 `@/` 解析到真实 png 文件后不会再二次映射，导致 PNG 被当 JS 解析。src/typings.d.ts 只管类型。
  '\\.(png|jpe?g|gif|webp|avif)$': '<rootDir>/test/mocks/fileMock.js',
  '\\.(css|less|scss|sass)$': '<rootDir>/test/mocks/styleMock.js',
  '^@/(.*)$': '<rootDir>/src/$1',
  '^@alipay/tc-chat-extensions': '<rootDir>/test/mocks/tc-chat-extensions.js',
  // @tc-chat/ui 的 es/ 是未转译 ESM，直接 import 会 SyntaxError。该包同时发了 CJS 的 lib/
  // （package.json main），故测试环境重定向到 lib/ 用真实实现：既省掉全量转译整个 UI 库的开销，
  // 也绕开 es/ 里的 .css/.less 副作用导入（lib/ 无此问题）。
  '^@tc-chat/ui/es/(.*)$': '<rootDir>/node_modules/@tc-chat/ui/lib/$1',
  // @avernet/a2a-chat-client：file: 依赖经 node_modules 解析会被 transformIgnorePatterns
  // 默认忽略（不转译包内 .ts 源码）——mapper 直指包源（唯一解析路径，防双注册：
  // 宿主只许包名顶/子两级 import，hostDir 钉板 grep 深引）。
  '^@avernet/a2a-chat-client$': '<rootDir>/../../packages/a2a-chat-client/src/index.ts',
  '^@avernet/a2a-chat-client/testing$': '<rootDir>/../../packages/a2a-chat-client/src/testing.ts',
  // @tc-chat/* 的 dist 引用了 @babel/runtime 的 esm helpers（同样是未转译 ESM）。
  // @babel/runtime 在 helpers/ 下发了等价 CJS 版本，重定向过去即可，无需再转译一遍 runtime。
  '^@babel/runtime/helpers/esm/(.*)$': '<rootDir>/node_modules/@babel/runtime/helpers/$1',
  '^react-syntax-highlighter/dist/esm/styles/prism$':
    '<rootDir>/node_modules/react-syntax-highlighter/dist/cjs/styles/prism/index.js',
};

// @tc-chat/{adapters,core,utils} 只发了 ESM dist（main===module===dist/index.js，无 CJS 产物），
// 无法像 ui 那样重定向，只能放开默认的 node_modules 忽略让 babel 转译它们。
// 这三个包的 dist 不含 .css/.less 导入，转译后可直接在 node 环境跑。
// tc-chat/ui's CJS MarkdownRenderer still imports @ant-design/colors/es from a
// nested dependency. DiceBear likewise ships ESM-only packages used by the bot
// avatar generator. Transform these package namespaces; the rest of
// node_modules stays ignored. tnpm resolves scoped packages through physical
// `_@scope_name@` directories, so include both normal and physical layouts.
// @ant-design/x-markdown 携嵌套 marked@16（main 直指 lib/marked.esm.js，ESM-only）：CJS
// 引用链 Parser.js require('marked') 落到该 ESM 文件，须转译才能在 node 环境加载。regex 按
// 每个 /node_modules/ 段重试，嵌套路径上 x-markdown 段与 marked 段都要豁免，缺一仍不会转译。
// 当前树根 marked@15 是 CJS（main=marked.cjs）故豁免暂不生效，升级后自动接住。
const transformIgnorePatterns = [
  '/node_modules/(?!@tc-chat/|_@tc-chat_|@ant-design/colors/|_@ant-design_colors@|@ant-design/x-markdown|_@ant-design_x-markdown@|marked/|_marked@|@dicebear/|_@dicebear_|@babel/runtime/|_@babel_runtime@)',
  '\\.pnp\\.[^\\\\/]+$',
];

const testMatch = ['<rootDir>/test/**/*.(test|spec|e2e).(ts|tsx|js|jsx)'];

// 形态槽位默认注册（组件经 getExtensionSlots() 解析）：因 jest.mock 缓存污染，
// setup 不能整体预加载 empty.ts 的真实 UI 组件图（见 test/setup/registerExtensionSlots.ts 头注释）。
// resizeObserverMock 为纯 jsdom polyfill（Radix use-size），与槽位注册互无依赖；
// 两项需同时存在于单子项 setup（dev 合并时误配为后者覆盖前者）。
// jest 的 projects 配置不继承根级字段，project 内需重复引用（与 testMatch/transform 同理）。
const setupFiles = [
  '<rootDir>/test/mocks/resizeObserverMock.js',
  '<rootDir>/test/setup/registerExtensionSlots.ts',
];

module.exports = {
  testEnvironment: 'node',
  testEnvironmentOptions: {},
  testMatch,
  transform,
  moduleNameMapper,
  transformIgnorePatterns,
  // Radix UI 的 Popper/Select/Popover/Tooltip 在 jsdom 下异步渲染较慢，
  // 默认 5000ms 超时不足，统一设为 30000ms 避免环境性超时。
  testTimeout: 30000,
  setupFiles,
  // 标记 `@jest-environment` docblock生效；test 目录中带 `/** @jest-environment jsdom */` 的测试自动使用 jsdom
  projects: [
    {
      displayName: 'node',
      testEnvironment: 'node',
      testMatch,
      transform,
      moduleNameMapper,
      transformIgnorePatterns,
      setupFiles: [
        '<rootDir>/test/mocks/resizeObserverMock.js',
        // 死循环熔断：Maximum update depth exceeded 出现的第一帧即抛错变红，
        // 防止同步渲染循环饿死事件循环把 jest 挂死到 CI OOM（见该文件头注释）。
        '<rootDir>/test/mocks/renderLoopTripwire.js',
      ],
      testTimeout: 30000,
      setupFiles,
    },
  ],
};
