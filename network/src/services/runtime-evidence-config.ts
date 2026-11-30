import { constants } from "node:fs"
import { open } from "node:fs/promises"

const MAX_SECRET_BYTES = 8_192

export const readRuntimeEvidenceSecret = async (
  path: string,
  label: string,
): Promise<string> => {
  try {
    const file = await open(path, constants.O_RDONLY | constants.O_NONBLOCK)
    try {
      const entry = await file.stat()
      if (!entry.isFile() || entry.size > MAX_SECRET_BYTES) {
        throw new Error("Expected a bounded regular file.")
      }
      const buffer = Buffer.alloc(MAX_SECRET_BYTES + 1)
      let bytesRead = 0
      while (bytesRead < buffer.length) {
        const part = await file.read(buffer, bytesRead, buffer.length - bytesRead, bytesRead)
        if (part.bytesRead === 0) break
        bytesRead += part.bytesRead
      }
      const value = buffer.toString("utf8", 0, bytesRead).trim()
      if (bytesRead > MAX_SECRET_BYTES || !value) {
        throw new Error("Expected a non-empty bounded secret.")
      }
      return value
    } finally {
      await file.close()
    }
  } catch {
    throw new Error(`Could not read ${label} from a non-empty regular file of at most 8 KiB.`)
  }
}

export const loadRuntimeEvidenceDatabaseUrl = async (): Promise<string> => {
  const direct = process.env.QRTRUST_NETWORK_DATABASE_URL?.trim()
  const path = process.env.QRTRUST_NETWORK_DATABASE_URL_FILE?.trim()
  if (direct && path) {
    throw new Error("Set only one of QRTRUST_NETWORK_DATABASE_URL or QRTRUST_NETWORK_DATABASE_URL_FILE.")
  }
  if (path) {
    return readRuntimeEvidenceSecret(path, "the database URL")
  }
  if (!direct) {
    throw new Error("Set QRTRUST_NETWORK_DATABASE_URL or QRTRUST_NETWORK_DATABASE_URL_FILE.")
  }
  return direct
}
