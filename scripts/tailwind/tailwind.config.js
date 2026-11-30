// Builds static/css/tailwind.css (npm run build:css) from the classes the dashboard's
// templates and scripts still use. The classes are read from the files, so a class
// built from pieces at run time is missing: write it out in full.
module.exports = {
    content: ['./templates/**/*.html', './static/js/**/*.js'],
    darkMode: 'class',
};
