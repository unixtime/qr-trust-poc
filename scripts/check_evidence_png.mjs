import { readFileSync } from "node:fs"
import { hasCompletePngStructure } from "../network/src/services/png-artifact.mjs"

process.exitCode = hasCompletePngStructure(readFileSync(process.argv[2])) ? 0 : 1
