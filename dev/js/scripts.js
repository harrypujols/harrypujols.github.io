const FRAMEWORK = {};

// ssg:imports:begin
import components from "./app/components.js";
import breakpoint from "./directives/breakpoint.js";
import render from "./directives/render.js";
import resizestop from "./directives/resizestop.js";
import retrieve from "./directives/retrieve.js";
import slideshow from "./components/slideshow.js";
import test from "./components/test.js";
import run from "./app/run.js";
// ssg:imports:end

((window, APP) => {
  // ssg:register:begin
  APP.directives = {
    components,
    breakpoint,
    render,
    resizestop,
    retrieve,
  };

  APP.components = {
    slideshow,
    test,
  };

  APP.start = {
    run,
  };
  // ssg:register:end

  APP.start.run(APP);
})(window, FRAMEWORK, undefined);
