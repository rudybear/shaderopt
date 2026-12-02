//! `GLSL.std.450` extended instructions.
//!
//! Scalar float functions use the numeric mode's precision (f32 `libm` results in `f32`/`f16`
//! modes, f64 in `f64` mode). Compound functions follow the GLSL definitions step by step with a
//! rounding after every step (`mix`, `smoothstep`, `normalize = v * inversesqrt(dot(v, v))`,
//! `length = sqrt(dot(v, v))`, `reflect`, `refract`); GPUs may fuse steps, so these are
//! approximations at the ULP level. `Determinant` and `MatrixInverse` are computed in f64 and
//! rounded once.

use anyhow::Result;
use anyhow::anyhow;
use anyhow::bail;
use rspirv::dr::Instruction;
use rspirv::dr::Operand;
use spirv::GlslStd450Op;

use super::Kind;
use super::exec::Invocation;
use super::value::Fp;
use super::value::Value;
use super::value::frexp;
use super::value::from_f16_bits;
use super::value::map1;
use super::value::map2;
use super::value::map3;
use super::value::mk_int;
use super::value::to_f16_bits;

fn vec_f(fp: Fp, v: &[f64]) -> Value {
    Value::V(v.iter().map(|x| Value::F(fp.round(*x))).collect())
}

fn sub_v(fp: Fp, a: &[f64], b: &[f64]) -> Vec<f64> {
    a.iter().zip(b).map(|(x, y)| fp.sub(*x, *y)).collect()
}

fn scale_v(fp: Fp, a: &[f64], s: f64) -> Vec<f64> {
    a.iter().map(|x| fp.mul(*x, s)).collect()
}

/// Evaluates GLSL.std.450 instruction `n` of `inst`.
pub fn glsl(inv: &mut Invocation<'_>, inst: &Instruction, n: u32) -> Result<Value> {
    let op = GlslStd450Op::from_u32(n)
        .ok_or_else(|| anyhow!("unknown GLSL.std.450 instruction #{n}"))?;
    let rt = inst
        .result_type
        .ok_or_else(|| anyhow!("OpExtInst without result type"))?;
    let ids: Vec<u32> = inst.operands[2..]
        .iter()
        .map(|o| match o {
            Operand::IdRef(id) => Ok(*id),
            other => Err(anyhow!("unexpected ext-inst operand {other:?}")),
        })
        .collect::<Result<_>>()?;
    let args: Vec<Value> = ids
        .iter()
        .map(|id| inv.vals[*id as usize].clone())
        .collect();
    let arg = |i: usize| -> Result<&Value> {
        args.get(i)
            .ok_or_else(|| anyhow!("{op:?}: missing operand {i}"))
    };
    let kind = inv.prog.scalar_kind(rt);
    let fp = match kind {
        Ok(Kind::Float { width }) => Fp {
            prec: inv.prog.mode.prec(width),
        },
        _ => Fp {
            prec: super::value::Prec::P64,
        },
    };
    let signed = matches!(kind, Ok(Kind::Int { signed: true }));

    macro_rules! f1 {
        ($m:ident) => {
            map1(arg(0)?, &mut |x| Ok(Value::F(fp.$m(x.as_f()?))))
        };
    }
    macro_rules! f2 {
        ($m:ident) => {
            map2(arg(0)?, arg(1)?, &mut |x, y| {
                Ok(Value::F(fp.$m(x.as_f()?, y.as_f()?)))
            })
        };
    }
    macro_rules! f3 {
        ($m:ident) => {
            map3(arg(0)?, arg(1)?, arg(2)?, &mut |x, y, z| {
                Ok(Value::F(fp.$m(x.as_f()?, y.as_f()?, z.as_f()?)))
            })
        };
    }
    macro_rules! i1 {
        ($f:expr) => {
            map1(arg(0)?, &mut |x| Ok(mk_int(signed, $f(x.as_bits()?))))
        };
    }
    macro_rules! i2 {
        ($f:expr) => {
            map2(arg(0)?, arg(1)?, &mut |x, y| {
                Ok(mk_int(signed, $f(x.as_bits()?, y.as_bits()?)))
            })
        };
    }
    macro_rules! i3 {
        ($f:expr) => {
            map3(arg(0)?, arg(1)?, arg(2)?, &mut |x, y, z| {
                Ok(mk_int(signed, $f(x.as_bits()?, y.as_bits()?, z.as_bits()?)))
            })
        };
    }

    match op {
        GlslStd450Op::Round => f1!(round_away),
        GlslStd450Op::RoundEven => f1!(round_even),
        GlslStd450Op::Trunc => f1!(trunc),
        GlslStd450Op::FAbs => f1!(abs),
        GlslStd450Op::SAbs => i1!(|a: u32| (a as i32).wrapping_abs() as u32),
        GlslStd450Op::FSign => f1!(sign),
        GlslStd450Op::SSign => i1!(|a: u32| (a as i32).signum() as u32),
        GlslStd450Op::Floor => f1!(floor),
        GlslStd450Op::Ceil => f1!(ceil),
        GlslStd450Op::Fract => f1!(fract),
        GlslStd450Op::Radians => f1!(radians),
        GlslStd450Op::Degrees => f1!(degrees),
        GlslStd450Op::Sin => f1!(sin),
        GlslStd450Op::Cos => f1!(cos),
        GlslStd450Op::Tan => f1!(tan),
        GlslStd450Op::Asin => f1!(asin),
        GlslStd450Op::Acos => f1!(acos),
        GlslStd450Op::Atan => f1!(atan),
        GlslStd450Op::Sinh => f1!(sinh),
        GlslStd450Op::Cosh => f1!(cosh),
        GlslStd450Op::Tanh => f1!(tanh),
        GlslStd450Op::Asinh => f1!(asinh),
        GlslStd450Op::Acosh => f1!(acosh),
        GlslStd450Op::Atanh => f1!(atanh),
        GlslStd450Op::Atan2 => f2!(atan2),
        GlslStd450Op::Pow => f2!(pow),
        GlslStd450Op::Exp => f1!(exp),
        GlslStd450Op::Log => f1!(log),
        GlslStd450Op::Exp2 => f1!(exp2),
        GlslStd450Op::Log2 => f1!(log2),
        GlslStd450Op::Sqrt => f1!(sqrt),
        GlslStd450Op::InverseSqrt => f1!(inversesqrt),
        GlslStd450Op::Determinant => {
            let m = matrix(arg(0)?)?;
            Ok(Value::F(fp.round(det(&m)?)))
        }
        GlslStd450Op::MatrixInverse => {
            let m = matrix(arg(0)?)?;
            let inv_m = inverse(&m)?;
            Ok(Value::V(inv_m.iter().map(|c| vec_f(fp, c)).collect()))
        }
        GlslStd450Op::Modf | GlslStd450Op::ModfStruct => {
            let x = arg(0)?;
            let whole = map1(x, &mut |v| Ok(Value::F(fp.trunc(v.as_f()?))))?;
            let frac = map2(x, &whole, &mut |v, w| {
                Ok(Value::F(fp.sub(v.as_f()?, w.as_f()?)))
            })?;
            if op == GlslStd450Op::Modf {
                let p = match arg(1)? {
                    Value::Ptr(p) => p.clone(),
                    other => bail!(
                        "Modf: second operand is {}, not a pointer",
                        other.describe()
                    ),
                };
                inv.write_ptr(&p, whole)?;
                Ok(frac)
            } else {
                Ok(Value::V(vec![frac, whole]))
            }
        }
        GlslStd450Op::FMin | GlslStd450Op::NMin => f2!(min),
        GlslStd450Op::FMax | GlslStd450Op::NMax => f2!(max),
        GlslStd450Op::UMin => i2!(|a: u32, b: u32| a.min(b)),
        GlslStd450Op::SMin => i2!(|a: u32, b: u32| (a as i32).min(b as i32) as u32),
        GlslStd450Op::UMax => i2!(|a: u32, b: u32| a.max(b)),
        GlslStd450Op::SMax => i2!(|a: u32, b: u32| (a as i32).max(b as i32) as u32),
        GlslStd450Op::FClamp | GlslStd450Op::NClamp => f3!(clamp),
        GlslStd450Op::UClamp => i3!(|x: u32, lo: u32, hi: u32| x.max(lo).min(hi)),
        GlslStd450Op::SClamp => {
            i3!(|x: u32, lo: u32, hi: u32| (x as i32).max(lo as i32).min(hi as i32) as u32)
        }
        GlslStd450Op::FMix => f3!(mix),
        GlslStd450Op::IMix => bail!("IMix is not supported"),
        GlslStd450Op::Step => f2!(step),
        GlslStd450Op::SmoothStep => f3!(smoothstep),
        GlslStd450Op::Fma => f3!(fma),
        GlslStd450Op::Frexp | GlslStd450Op::FrexpStruct => {
            let x = arg(0)?;
            let mant = map1(x, &mut |v| Ok(Value::F(fp.round(frexp(v.as_f()?).0))))?;
            let exp = map1(x, &mut |v| Ok(Value::I32(frexp(v.as_f()?).1)))?;
            if op == GlslStd450Op::Frexp {
                let p = match arg(1)? {
                    Value::Ptr(p) => p.clone(),
                    other => bail!(
                        "Frexp: second operand is {}, not a pointer",
                        other.describe()
                    ),
                };
                inv.write_ptr(&p, exp)?;
                Ok(mant)
            } else {
                Ok(Value::V(vec![mant, exp]))
            }
        }
        GlslStd450Op::Ldexp => {
            let x = arg(0)?;
            let e = arg(1)?;
            match e {
                Value::V(_) => map2(x, e, &mut |v, e| {
                    Ok(Value::F(fp.ldexp(v.as_f()?, e.as_bits()? as i32)))
                }),
                e => {
                    let e = e.as_bits()? as i32;
                    map1(x, &mut |v| Ok(Value::F(fp.ldexp(v.as_f()?, e))))
                }
            }
        }
        GlslStd450Op::PackHalf2x16 => {
            let v = arg(0)?.floats()?;
            if v.len() != 2 {
                bail!("PackHalf2x16 needs a vec2");
            }
            Ok(Value::U32(
                to_f16_bits(v[0]) as u32 | ((to_f16_bits(v[1]) as u32) << 16),
            ))
        }
        GlslStd450Op::UnpackHalf2x16 => {
            let b = arg(0)?.as_bits()?;
            Ok(Value::V(vec![
                Value::F(fp.round(from_f16_bits(b as u16))),
                Value::F(fp.round(from_f16_bits((b >> 16) as u16))),
            ]))
        }
        GlslStd450Op::PackUnorm4x8 | GlslStd450Op::PackSnorm4x8 => {
            let v = arg(0)?.floats()?;
            if v.len() != 4 {
                bail!("{op:?} needs a vec4");
            }
            let snorm = op == GlslStd450Op::PackSnorm4x8;
            let mut out = 0u32;
            for (i, c) in v.iter().enumerate() {
                let q = if snorm {
                    (c.clamp(-1.0, 1.0) * 127.0).round() as i32 as u8
                } else {
                    (c.clamp(0.0, 1.0) * 255.0).round() as u8
                };
                out |= (q as u32) << (8 * i);
            }
            Ok(Value::U32(out))
        }
        GlslStd450Op::PackUnorm2x16 | GlslStd450Op::PackSnorm2x16 => {
            let v = arg(0)?.floats()?;
            if v.len() != 2 {
                bail!("{op:?} needs a vec2");
            }
            let snorm = op == GlslStd450Op::PackSnorm2x16;
            let mut out = 0u32;
            for (i, c) in v.iter().enumerate() {
                let q = if snorm {
                    (c.clamp(-1.0, 1.0) * 32767.0).round() as i32 as u16
                } else {
                    (c.clamp(0.0, 1.0) * 65535.0).round() as u16
                };
                out |= (q as u32) << (16 * i);
            }
            Ok(Value::U32(out))
        }
        GlslStd450Op::UnpackUnorm4x8 => {
            let b = arg(0)?.as_bits()?;
            Ok(Value::V(
                (0..4)
                    .map(|i| Value::F(fp.round(((b >> (8 * i)) & 0xff) as f64 / 255.0)))
                    .collect(),
            ))
        }
        GlslStd450Op::UnpackSnorm4x8 => {
            let b = arg(0)?.as_bits()?;
            Ok(Value::V(
                (0..4)
                    .map(|i| {
                        Value::F(fp.round(
                            (((b >> (8 * i)) & 0xff) as u8 as i8 as f64 / 127.0).clamp(-1.0, 1.0),
                        ))
                    })
                    .collect(),
            ))
        }
        GlslStd450Op::UnpackUnorm2x16 => {
            let b = arg(0)?.as_bits()?;
            Ok(Value::V(
                (0..2)
                    .map(|i| Value::F(fp.round(((b >> (16 * i)) & 0xffff) as f64 / 65535.0)))
                    .collect(),
            ))
        }
        GlslStd450Op::UnpackSnorm2x16 => {
            let b = arg(0)?.as_bits()?;
            Ok(Value::V(
                (0..2)
                    .map(|i| {
                        Value::F(
                            fp.round(
                                (((b >> (16 * i)) & 0xffff) as u16 as i16 as f64 / 32767.0)
                                    .clamp(-1.0, 1.0),
                            ),
                        )
                    })
                    .collect(),
            ))
        }
        GlslStd450Op::PackDouble2x32 | GlslStd450Op::UnpackDouble2x32 => {
            bail!("{op:?} is not supported")
        }
        GlslStd450Op::Length => {
            let v = arg(0)?.floats()?;
            Ok(Value::F(fp.sqrt(fp.dot(&v, &v))))
        }
        GlslStd450Op::Distance => {
            let d = sub_v(fp, &arg(0)?.floats()?, &arg(1)?.floats()?);
            Ok(Value::F(fp.sqrt(fp.dot(&d, &d))))
        }
        GlslStd450Op::Cross => {
            let a = arg(0)?.floats()?;
            let b = arg(1)?.floats()?;
            if a.len() != 3 || b.len() != 3 {
                bail!("Cross needs vec3 operands");
            }
            let c = |i: usize, j: usize| fp.sub(fp.mul(a[i], b[j]), fp.mul(a[j], b[i]));
            Ok(Value::V(vec![
                Value::F(c(1, 2)),
                Value::F(c(2, 0)),
                Value::F(c(0, 1)),
            ]))
        }
        GlslStd450Op::Normalize => {
            let v = arg(0)?.floats()?;
            let s = fp.inversesqrt(fp.dot(&v, &v));
            Ok(vec_f(fp, &scale_v(fp, &v, s)))
        }
        GlslStd450Op::FaceForward => {
            let n = arg(0)?.floats()?;
            let i = arg(1)?.floats()?;
            let nref = arg(2)?.floats()?;
            let flip = fp.dot(&nref, &i) >= 0.0;
            Ok(vec_f(
                fp,
                &n.iter()
                    .map(|x| if flip { fp.neg(*x) } else { *x })
                    .collect::<Vec<_>>(),
            ))
        }
        GlslStd450Op::Reflect => {
            let i = arg(0)?.floats()?;
            let n = arg(1)?.floats()?;
            let k = fp.mul(2.0, fp.dot(&n, &i));
            Ok(vec_f(fp, &sub_v(fp, &i, &scale_v(fp, &n, k))))
        }
        GlslStd450Op::Refract => {
            let i = arg(0)?.floats()?;
            let n = arg(1)?.floats()?;
            let eta = arg(2)?.as_f()?;
            let ndi = fp.dot(&n, &i);
            let k = fp.sub(1.0, fp.mul(fp.mul(eta, eta), fp.sub(1.0, fp.mul(ndi, ndi))));
            if k < 0.0 {
                Ok(Value::V(vec![Value::F(0.0); i.len()]))
            } else {
                let s = fp.add(fp.mul(eta, ndi), fp.sqrt(k));
                Ok(vec_f(
                    fp,
                    &sub_v(fp, &scale_v(fp, &i, eta), &scale_v(fp, &n, s)),
                ))
            }
        }
        GlslStd450Op::FindILsb => i1!(|a: u32| if a == 0 { u32::MAX } else { a.trailing_zeros() }),
        GlslStd450Op::FindSMsb => i1!(|a: u32| {
            let s = a as i32;
            let v = if s < 0 { !a } else { a };
            if v == 0 {
                u32::MAX
            } else {
                31 - v.leading_zeros()
            }
        }),
        GlslStd450Op::FindUMsb => i1!(|a: u32| if a == 0 {
            u32::MAX
        } else {
            31 - a.leading_zeros()
        }),
        GlslStd450Op::InterpolateAtCentroid
        | GlslStd450Op::InterpolateAtSample
        | GlslStd450Op::InterpolateAtOffset => {
            bail!("{op:?} is not supported")
        }
    }
}

/// Column-major matrix as `cols[j][i]`.
fn matrix(v: &Value) -> Result<Vec<Vec<f64>>> {
    v.as_vec()?.iter().map(|c| c.floats()).collect()
}

fn det(m: &[Vec<f64>]) -> Result<f64> {
    let n = m.len();
    if n == 0 || m.iter().any(|c| c.len() != n) {
        bail!("Determinant of a non-square matrix");
    }
    // Gaussian elimination with partial pivoting on a row-major copy.
    let mut a: Vec<Vec<f64>> = (0..n).map(|i| (0..n).map(|j| m[j][i]).collect()).collect();
    let mut d = 1.0;
    for k in 0..n {
        let p = (k..n)
            .max_by(|&x, &y| {
                a[x][k]
                    .abs()
                    .partial_cmp(&a[y][k].abs())
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .unwrap();
        if a[p][k] == 0.0 {
            return Ok(0.0);
        }
        if p != k {
            a.swap(p, k);
            d = -d;
        }
        d *= a[k][k];
        for i in k + 1..n {
            let f = a[i][k] / a[k][k];
            for j in k..n {
                a[i][j] -= f * a[k][j];
            }
        }
    }
    Ok(d)
}

fn inverse(m: &[Vec<f64>]) -> Result<Vec<Vec<f64>>> {
    let n = m.len();
    if n == 0 || m.iter().any(|c| c.len() != n) {
        bail!("MatrixInverse of a non-square matrix");
    }
    let mut a: Vec<Vec<f64>> = (0..n).map(|i| (0..n).map(|j| m[j][i]).collect()).collect();
    let mut inv: Vec<Vec<f64>> = (0..n)
        .map(|i| (0..n).map(|j| if i == j { 1.0 } else { 0.0 }).collect())
        .collect();
    for k in 0..n {
        let p = (k..n)
            .max_by(|&x, &y| {
                a[x][k]
                    .abs()
                    .partial_cmp(&a[y][k].abs())
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .unwrap();
        a.swap(p, k);
        inv.swap(p, k);
        let piv = a[k][k];
        // Singular: GLSL says the result is undefined; produce inf/nan like a GPU would.
        for j in 0..n {
            a[k][j] /= piv;
            inv[k][j] /= piv;
        }
        for i in 0..n {
            if i != k {
                let f = a[i][k];
                for j in 0..n {
                    a[i][j] -= f * a[k][j];
                    inv[i][j] -= f * inv[k][j];
                }
            }
        }
    }
    // Back to column-major.
    Ok((0..n)
        .map(|j| (0..n).map(|i| inv[i][j]).collect())
        .collect())
}
