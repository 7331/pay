export default {
  forbidden: [
    { name: "no-cycles", severity: "error", from: {}, to: { circular: true } },
    {
      name: "shared-code-cannot-import-pages",
      severity: "error",
      from: { path: "^src/(components|hooks|lib)/" },
      to: { path: "^src/pages/" },
    },
    {
      name: "libraries-cannot-import-components-or-hooks",
      severity: "error",
      from: { path: "^src/lib/" },
      to: { path: "^src/(components|hooks)/" },
    },
    { name: "only-the-entry-point-starts-the-app", severity: "error", from: {}, to: { path: "^src/main\\.tsx$" } },
  ],
  options: {
    doNotFollow: { path: "node_modules" },
    tsConfig: { fileName: "tsconfig.app.json" },
    tsPreCompilationDeps: true,
  },
}
