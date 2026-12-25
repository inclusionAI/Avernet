import { packStyles } from './scripts/pack-styles.mjs';
export default {
  plugins: [packStyles()],
  define: {
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  esbuild: {
    jsx: 'transform',
    // Keep the host's React runtime and share its element factory across JSX call sites.
    jsxFactory: 'panelElement',
    jsxInject: "import hostReact from 'react'; const panelElement = hostReact.createElement",
    jsxFragment: 'React.Fragment',
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    lib: {
      entry: 'src/index.ts',
      name: 'bcsPanel',
      formats: ['umd'],
      fileName: () => 'index.umd.js',
    },
    rollupOptions: {
      external: ['react', 'react-dom'],
      output: {
        exports: 'named',
        globals: {
          react: 'React',
          'react-dom': 'ReactDOM',
        },
      },
    },
  },
};
