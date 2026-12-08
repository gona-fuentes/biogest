/** @type {import('tailwindcss').Config} */
// Configuración de Tailwind para Biogest.
//
// El CSS se compila dentro del proyecto y se sirve desde static/css/biogest.css.
// Antes se cargaba el compilador desde cdn.tailwindcss.com, que la red del
// hospital bloquea: el sitio quedaba sin estilos. Compilado localmente, la
// interfaz no depende de ningún servicio externo.
//
// Para regenerar la hoja después de agregar clases nuevas en las plantillas:
//   npm install
//   npm run css
module.exports = {
  content: [
    './templates/**/*.html',
    './biopsias/**/*.py',
    './usuarios/**/*.py',
  ],
  theme: {
    extend: {
      colors: {
        clinica: '#064e3b',    // Verde oscuro esmeralda
        patologia: '#10b981',  // Verde esmeralda brillante
        darkbg: '#111827',     // Fondo oscuro degradado
        critico: '#ef4444',    // Rojo de alerta médica
      },
    },
  },
  plugins: [],
}
