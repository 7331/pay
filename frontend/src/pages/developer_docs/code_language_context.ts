// The language every request on the page is shown in: picking aiohttp on one shows aiohttp on all of them.
import { createContext } from "react"

import type { CodeLanguage } from "@/pages/developer_docs/request_example_builder"

type CodeLanguageChoice = { codeLanguage: CodeLanguage; chooseCodeLanguage(codeLanguage: CodeLanguage): void }

export const CodeLanguageContext = createContext<CodeLanguageChoice>({ codeLanguage: "sdk", chooseCodeLanguage: () => undefined })
