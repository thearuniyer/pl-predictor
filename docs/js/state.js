// Shared, mutable page state. Modules import this object and change its fields; a plain
// `export let` could not be reassigned from another module.
export const state = {
  data: null, // the parsed data.json
  sortKey: "exp_points",
  sortDir: "desc",
  activeMetric: "brier",
  fixturesView: "club",
};
