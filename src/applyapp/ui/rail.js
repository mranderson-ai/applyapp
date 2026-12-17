"use strict";

try {
  if (localStorage.getItem("applyapp-rail") === "collapsed") {
    document.documentElement.classList.add("rail-collapsed");
  }
} catch (err) {}
