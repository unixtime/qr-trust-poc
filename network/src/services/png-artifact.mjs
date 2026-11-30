import { Buffer } from "node:buffer"

const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
const chunkOverhead = 12
const crcTable = Uint32Array.from({ length: 256 }, (_, index) => {
  let remainder = index
  for (let bit = 0; bit < 8; bit += 1) {
    remainder = (remainder & 1) !== 0
      ? 0xedb88320 ^ (remainder >>> 1)
      : remainder >>> 1
  }
  return remainder
})

/** @param {Buffer} chunk */
function crc32(chunk) {
  let remainder = 0xffffffff
  for (const byte of chunk) {
    remainder = crcTable[(remainder ^ byte) & 0xff] ^ (remainder >>> 8)
  }
  return (~remainder) >>> 0
}

// Check PNG framing and transfer integrity without decoding image data.
/** @param {Buffer} bytes */
export function hasCompletePngStructure(bytes) {
  if (!bytes.subarray(0, signature.length).equals(signature)) {
    return false
  }

  let hasImageData = false
  for (let offset = signature.length; offset + chunkOverhead <= bytes.length;) {
    const length = bytes.readUInt32BE(offset)
    if (length > 0x7fffffff || length > bytes.length - offset - chunkOverhead) {
      return false
    }

    const typeStart = offset + 4
    const dataStart = offset + 8
    const crcStart = dataStart + length
    const type = bytes.toString("latin1", typeStart, dataStart)
    if (!/^[A-Za-z]{4}$/.test(type) ||
        crc32(bytes.subarray(typeStart, crcStart)) !== bytes.readUInt32BE(crcStart)) {
      return false
    }

    const first = offset === signature.length
    if (first || type === "IHDR") {
      if (!first || type !== "IHDR" || length !== 13) {
        return false
      }
      const width = bytes.readUInt32BE(dataStart)
      const height = bytes.readUInt32BE(dataStart + 4)
      if (width === 0 || height === 0 || width > 0x7fffffff || height > 0x7fffffff) {
        return false
      }
    }

    offset = crcStart + 4
    if (type === "IDAT" && length > 0) {
      hasImageData = true
    }
    if (type === "IEND") {
      return hasImageData && length === 0 && offset === bytes.length
    }
  }

  return false
}
