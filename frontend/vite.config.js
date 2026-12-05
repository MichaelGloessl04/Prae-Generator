import {defineConfig} from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({
  plugins:[vue()],
  resolve:{alias:{vue:'vue/dist/vue.esm-bundler.js'}},
  optimizeDeps:{include:['smol-toml']},
  server:{proxy:{'/api':'http://127.0.0.1:8000'}}
})
