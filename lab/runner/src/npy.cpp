#include "npy.h"

#include <array>
#include <cstring>
#include <fstream>
#include <limits>
#include <stdexcept>
#include <string>

static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);

#if defined(__BYTE_ORDER__) && defined(__ORDER_LITTLE_ENDIAN__) && \
    __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "npy.cpp copies '<f4' payloads verbatim and requires a little-endian host"
#endif

namespace shaderlab {

namespace {

// Resource caps: a header never exceeds 64 KiB and a payload never exceeds 1 GiB
// (8192 x 8192 RGBA float32). Both are checked before any allocation or read.
constexpr uint64_t kMaxHeaderBytes = 64 * 1024;
constexpr uint64_t kMaxPayloadBytes = uint64_t(1) << 30;
constexpr uint64_t kMaxElements = kMaxPayloadBytes / sizeof(float);
constexpr uint64_t kChannels = 4;
constexpr size_t kMaxDims = 8;

[[noreturn]] void fail(const std::string& path, const std::string& what) {
  throw std::runtime_error(path + ": " + what);
}

// Iterative, non-evaluating reader for the fixed subset of the Python dict repr that
// the image contract defines: 'descr', 'fortran_order', 'shape', and extra fields whose
// values are flat scalars or one level of (...)/[...]. Anything else is rejected.
class HeaderParser {
 public:
  HeaderParser(const std::string& path, const std::string& text) : path_(path), t_(text) {}

  void parse() {
    skipWs();
    expect('{');
    while (true) {
      skipWs();
      if (accept('}')) {
        break;
      }
      const std::string key = parseString();
      skipWs();
      expect(':');
      skipWs();
      if (key == "descr") {
        setOnce(hasDescr_, "descr");
        descr_ = parseString();
      } else if (key == "fortran_order") {
        setOnce(hasFortran_, "fortran_order");
        fortranOrder_ = parseBool();
      } else if (key == "shape") {
        setOnce(hasShape_, "shape");
        parseShape();
      } else {
        skipValue();
      }
      skipWs();
      if (accept(',')) {
        continue;
      }
      if (accept('}')) {
        break;
      }
      fail(path_, "malformed .npy header dict");
    }
    skipWs();
    if (pos_ != t_.size()) {
      fail(path_, "trailing bytes after the .npy header dict");
    }
    if (!hasDescr_ || !hasFortran_ || !hasShape_) {
      fail(path_, "incomplete .npy header: 'descr', 'fortran_order' and 'shape' are required");
    }
  }

  [[nodiscard]] const std::string& descr() const {
    return descr_;
  }
  [[nodiscard]] bool fortranOrder() const {
    return fortranOrder_;
  }
  [[nodiscard]] const std::vector<uint64_t>& dims() const {
    return dims_;
  }

 private:
  static bool isSpace(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
  }
  static bool isDigit(char c) {
    return c >= '0' && c <= '9';
  }

  [[nodiscard]] char peek() const {
    return pos_ < t_.size() ? t_[pos_] : '\0';
  }
  bool accept(char c) {
    if (peek() != c) {
      return false;
    }
    ++pos_;
    return true;
  }
  void expect(char c) {
    if (!accept(c)) {
      fail(path_, std::string("expected '") + c + "' in the .npy header");
    }
  }
  void skipWs() {
    while (pos_ < t_.size() && isSpace(t_[pos_])) {
      ++pos_;
    }
  }
  bool match(const char* literal) {
    const size_t n = std::strlen(literal);
    if (t_.compare(pos_, n, literal) != 0) {
      return false;
    }
    pos_ += n;
    return true;
  }
  void setOnce(bool& seen, const char* field) {
    if (seen) {
      fail(path_, std::string("duplicate '") + field + "' in the .npy header");
    }
    seen = true;
  }

  std::string parseString() {
    const char quote = peek();
    if (quote != '\'' && quote != '"') {
      fail(path_, "expected a quoted string in the .npy header");
    }
    ++pos_;
    const size_t start = pos_;
    while (pos_ < t_.size() && t_[pos_] != quote) {
      if (t_[pos_] == '\\' || t_[pos_] == '\n' || t_[pos_] == '\r' || t_[pos_] == '\0') {
        fail(path_, "unsupported escape in a .npy header string");
      }
      ++pos_;
    }
    if (pos_ >= t_.size()) {
      fail(path_, "unterminated string in the .npy header");
    }
    const std::string value = t_.substr(start, pos_ - start);
    ++pos_;
    return value;
  }

  bool parseBool() {
    if (match("True")) {
      return true;
    }
    if (match("False")) {
      return false;
    }
    fail(path_, "expected True or False in the .npy header");
  }

  uint64_t parseDim() {
    if (!isDigit(peek())) {
      fail(path_, "expected a dimension in the .npy header shape");
    }
    const size_t start = pos_;
    uint64_t value = 0;
    while (isDigit(peek())) {
      const uint64_t digit = uint64_t(peek() - '0');
      if (value > (std::numeric_limits<uint32_t>::max() - digit) / 10) {
        fail(path_, "dimension in the .npy header shape does not fit in uint32");
      }
      value = value * 10 + digit;
      ++pos_;
    }
    if (pos_ - start > 1 && t_[start] == '0' && value != 0) {
      fail(path_, "nonzero leading-zero integer in .npy shape");
    }
    return value;
  }

  void parseShape() {
    expect('(');
    while (true) {
      skipWs();
      if (accept(')')) {
        return;
      }
      if (dims_.size() >= kMaxDims) {
        fail(path_, "too many dimensions in the .npy header shape");
      }
      dims_.push_back(parseDim());
      skipWs();
      if (accept(',')) {
        continue;
      }
      if (accept(')')) {
        return;
      }
      fail(path_, "malformed shape in the .npy header");
    }
  }

  void skipScalar() {
    const char c = peek();
    if (c == '\'' || c == '"') {
      parseString();
      return;
    }
    if (match("True") || match("False") || match("None")) {
      return;
    }
    if (accept('-') || accept('+')) {
      if (!isDigit(peek()) && peek() != '.') {
        fail(path_, "malformed numeric .npy header extension");
      }
    }
    const size_t integerStart = pos_;
    bool hasDigits = false;
    bool nonzeroIntegerDigit = false;
    while (isDigit(peek())) {
      hasDigits = true;
      nonzeroIntegerDigit = nonzeroIntegerDigit || peek() != '0';
      ++pos_;
    }
    const size_t integerDigits = pos_ - integerStart;
    bool isFloat = false;
    if (accept('.')) {
      isFloat = true;
      while (isDigit(peek())) {
        hasDigits = true;
        ++pos_;
      }
    }
    if (!hasDigits) {
      fail(path_, "undefined .npy header extension: unsupported field value");
    }
    if (accept('e') || accept('E')) {
      isFloat = true;
      accept('-') || accept('+');
      if (!isDigit(peek())) {
        fail(path_, "malformed exponent in .npy header extension");
      }
      while (isDigit(peek())) {
        ++pos_;
      }
    }
    if (!isFloat && integerDigits > 1 && t_[integerStart] == '0' && nonzeroIntegerDigit) {
      fail(path_, "nonzero leading-zero integer in .npy header extension");
    }
  }

  void skipValue() {
    const char open = peek();
    if (open != '(' && open != '[') {
      skipScalar();
      return;
    }
    const char close = (open == '(') ? ')' : ']';
    ++pos_;
    skipWs();
    if (accept(close)) {
      return;
    }
    while (true) {
      skipScalar();
      skipWs();
      if (accept(close)) {
        return;
      }
      expect(',');
      skipWs();
      if (accept(close)) {
        return;
      }
    }
  }

  const std::string& path_;
  const std::string& t_;
  size_t pos_ = 0;
  std::string descr_;
  std::vector<uint64_t> dims_;
  bool fortranOrder_ = false;
  bool hasDescr_ = false;
  bool hasFortran_ = false;
  bool hasShape_ = false;
};

// Elements of an (H, W, 4) float32 image, rejecting anything past the payload cap.
uint64_t checkedElementCount(const std::string& path, uint64_t height, uint64_t width) {
  const uint64_t perRow = width * kChannels; // width <= UINT32_MAX
  if (height != 0 && perRow > kMaxElements / height) {
    fail(path,
         "image " + std::to_string(height) + "x" + std::to_string(width) +
             "x4 float32 exceeds the " + std::to_string(kMaxPayloadBytes) + "-byte payload cap");
  }
  return height * perRow;
}

} // namespace

NpyImage npyRead(const std::string& path) {
  std::ifstream f(path, std::ios::binary);
  if (!f) {
    fail(path, "cannot open");
  }
  f.seekg(0, std::ios::end);
  const std::streamoff fileEnd = f.tellg();
  f.seekg(0, std::ios::beg);
  if (fileEnd < 0 || !f) {
    fail(path, "cannot determine .npy file size");
  }
  const uint64_t fileSize = uint64_t(fileEnd);

  std::array<char, 8> prefix{};
  if (!f.read(prefix.data(), prefix.size()) || std::memcmp(prefix.data(), "\x93NUMPY", 6) != 0) {
    fail(path, "not a .npy file");
  }
  const unsigned major = static_cast<unsigned char>(prefix[6]);
  const unsigned minor = static_cast<unsigned char>(prefix[7]);
  const std::string version = std::to_string(major) + "." + std::to_string(minor);
  uint64_t lenFieldBytes = 0;
  if (major == 1) {
    lenFieldBytes = 2;
  } else if (major == 2 || major == 3) {
    lenFieldBytes = 4;
  } else {
    fail(path, "unsupported .npy version " + version);
  }
  if (minor != 0) {
    fail(path, "unsupported .npy version " + version);
  }

  std::array<unsigned char, 4> lenField{};
  if (!f.read(reinterpret_cast<char*>(lenField.data()), std::streamsize(lenFieldBytes))) {
    fail(path, "truncated .npy header length");
  }
  uint64_t headerLen = 0;
  for (uint64_t i = lenFieldBytes; i-- > 0;) {
    headerLen = (headerLen << 8) | lenField[i];
  }
  if (headerLen == 0) {
    fail(path, "empty .npy header");
  }
  if (headerLen > kMaxHeaderBytes) {
    fail(path,
         ".npy header of " + std::to_string(headerLen) + " bytes exceeds the " +
             std::to_string(kMaxHeaderBytes) + "-byte cap");
  }
  const uint64_t headerStart = 8 + lenFieldBytes;
  if (fileSize < headerStart || fileSize - headerStart < headerLen) {
    fail(path, "truncated .npy header");
  }

  std::string header(size_t(headerLen), '\0');
  if (!f.read(&header[0], std::streamsize(headerLen))) {
    fail(path, "truncated .npy header");
  }
  if (header.back() != '\n') {
    fail(path, "unterminated .npy header");
  }

  HeaderParser parser(path, header);
  parser.parse();
  if (parser.descr() != "<f4") {
    fail(path, ".npy dtype must be '<f4' (float32 little-endian), got '" + parser.descr() + "'");
  }
  if (parser.fortranOrder()) {
    fail(path, ".npy must be C order (fortran_order False)");
  }
  const std::vector<uint64_t>& dims = parser.dims();
  if (dims.size() != 3 || dims[2] != kChannels) {
    fail(path, ".npy shape must be (H, W, 4)");
  }

  const uint64_t count = checkedElementCount(path, dims[0], dims[1]);
  const uint64_t payloadBytes = count * sizeof(float); // count <= kMaxElements
  const uint64_t available = fileSize - (headerStart + headerLen);
  if (available != payloadBytes) {
    fail(path,
         ".npy data length mismatch: shape needs " + std::to_string(payloadBytes) +
             " bytes, file has " + std::to_string(available));
  }

  NpyImage img;
  img.height = static_cast<uint32_t>(dims[0]);
  img.width = static_cast<uint32_t>(dims[1]);
  img.data.resize(size_t(count));
  if (payloadBytes != 0 &&
      !f.read(reinterpret_cast<char*>(img.data.data()), std::streamsize(payloadBytes))) {
    fail(path, "truncated .npy data");
  }
  return img;
}

void npyWrite(const std::string& path, const NpyImage& img) {
  const uint64_t count = checkedElementCount(path, img.height, img.width);
  if (uint64_t(img.data.size()) != count) {
    fail(path,
         ".npy data length " + std::to_string(img.data.size()) + " does not match shape (" +
             std::to_string(img.height) + ", " + std::to_string(img.width) +
             ", 4) = " + std::to_string(count) + " floats");
  }

  std::string dict = "{'descr': '<f4', 'fortran_order': False, 'shape': (" +
                     std::to_string(img.height) + ", " + std::to_string(img.width) + ", 4), }";
  // total header (magic 6 + ver 2 + len 2 + dict + '\n') must be a multiple of 64
  const size_t total = 10 + dict.size() + 1;
  dict.append((64 - (total % 64)) % 64, ' ');
  dict.push_back('\n');
  if (uint64_t(dict.size()) > kMaxHeaderBytes || dict.size() > 0xFFFFu) {
    fail(path, ".npy header too large to write");
  }

  std::ofstream f(path, std::ios::binary);
  if (!f) {
    fail(path, "cannot write");
  }
  f.write("\x93NUMPY\x01\x00", 8);
  f.put(static_cast<char>(dict.size() & 0xFF));
  f.put(static_cast<char>((dict.size() >> 8) & 0xFF));
  f.write(dict.data(), static_cast<std::streamsize>(dict.size()));
  if (count != 0) {
    f.write(reinterpret_cast<const char*>(img.data.data()),
            static_cast<std::streamsize>(count * sizeof(float)));
  }
  f.flush();
  if (!f) {
    fail(path, "write failed");
  }
}

} // namespace shaderlab
