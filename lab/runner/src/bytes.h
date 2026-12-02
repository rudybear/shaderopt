#pragma once

#include <algorithm>
#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <span>
#include <stdexcept>

namespace shaderlab {

inline constexpr size_t kMaxUniformBlockBytes = 64 * 1024;

[[nodiscard]] inline size_t uniformBufferSize(uint32_t bytes) {
  if (bytes > kMaxUniformBlockBytes) {
    throw std::runtime_error("uniform block exceeds 64 KiB limit");
  }
  return std::max<size_t>(16, (size_t(bytes) + 15) & ~size_t(15));
}

template<typename T>
[[nodiscard]] T loadBytes(const uint8_t* source) {
  std::array<uint8_t, sizeof(T)> bytes{};
  std::copy_n(source, bytes.size(), bytes.begin());
  return std::bit_cast<T>(bytes);
}

template<typename T>
void storeBytes(uint8_t* destination, T value) {
  const auto bytes = std::bit_cast<std::array<uint8_t, sizeof(T)>>(value);
  std::copy(bytes.begin(), bytes.end(), destination);
}

template<typename T>
void writeUniformWords(std::span<uint8_t> destination, size_t offset, std::span<const T> values) {
  if (offset > destination.size() || values.size() > (destination.size() - offset) / sizeof(T)) {
    throw std::runtime_error("uniform offset out of block range");
  }
  for (size_t i = 0; i < values.size(); ++i) {
    storeBytes(destination.data() + offset + i * sizeof(T), values[i]);
  }
}

} // namespace shaderlab
