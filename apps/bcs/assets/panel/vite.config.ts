import { packStyles } from './scripts/pack-styles.mjs';
import { panelLiterals } from './scripts/panelLiterals';

export default ({ command }: { command: string }) => ({
  plugins: [packStyles(), panelLiterals],
  define: {
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  oxc: command === 'build' ? {
    jsx: { runtime: 'classic', pragma: 'panelElement', pragmaFrag: 'React.Fragment' },
    // Keep the host's React runtime and share its element factory across JSX call sites.
    jsxInject: "import hostReact from 'react'; const panelElement = hostReact.createElement",
    plugins: { styledComponents: { displayName: false, ssr: false, minify: true, pure: true } },
  } : { jsx: { runtime: 'automatic' } },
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
});
