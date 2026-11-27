// FFI around the sha1dc crate (same API shape as the shim in Schindelin s git patch), for pidx.
use sha1dc::Hasher;
use std::ffi::c_void;
use std::{ptr, slice};
#[no_mangle] pub unsafe extern "C" fn rsdc_new() -> *mut c_void { Box::into_raw(Box::new(Hasher::new())) as *mut c_void }
#[no_mangle] pub unsafe extern "C" fn rsdc_update(h: *mut c_void, data: *const u8, len: usize) { if len != 0 { (*(h as *mut Hasher)).update(slice::from_raw_parts(data, len)); } }
/// returns 0 on success, 1 if a collision attack was detected
#[no_mangle] pub unsafe extern "C" fn rsdc_final(h: *mut c_void, out: *mut u8) -> i32 {
    let hasher = *Box::from_raw(h as *mut Hasher);
    match hasher.finalize() { Ok(d) => { ptr::copy_nonoverlapping(d.as_bytes().as_ptr(), out, 20); 0 } Err(_) => 1 }
}
/// drops a hasher without finalizing it
#[no_mangle] pub unsafe extern "C" fn rsdc_free(h: *mut c_void) { drop(Box::from_raw(h as *mut Hasher)); }
