//! Offline HID plan inspection. The input image is read only.
use mtk_bt::rpa::hid::{self, Plan};

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn main() {
    let mut args = std::env::args_os().skip(1);
    let path = args
        .next()
        .expect("usage: hid-plan /path/to/bluetoothd [wanted-mask]");
    let wanted = args
        .next()
        .map_or(7, |arg| arg.to_str().unwrap().parse().unwrap());
    let image = std::fs::read(path).expect("read binary");
    // Plan contains only integers and byte arrays.
    let mut plan: Box<Plan> = unsafe { Box::new_zeroed().assume_init() };
    let resolved = hid::resolve(&image, wanted, &mut plan).expect("parse executable image");
    let mut patched = image.clone();
    println!("{resolved}");
    for (group, edits) in plan.groups.iter().enumerate() {
        if resolved & (1 << group) == 0 {
            continue;
        }
        let page = (edits[0].file_offset & !4095) as usize;
        let mut mismatched = image[page..page + 4096].to_vec();
        let last = edits.iter().rfind(|edit| edit.len != 0).unwrap();
        mismatched[last.file_offset as usize - page] ^= 1;
        let before = mismatched.clone();
        assert!(hid::apply_page(&plan, group, page as u64, &mut mismatched).is_err());
        assert_eq!(mismatched, before);
        let destination = &mut patched[page..page + 4096];
        assert_ne!(
            hid::apply_page(&plan, group, page as u64, destination).unwrap(),
            0
        );
        let once = destination.to_vec();
        hid::apply_page(&plan, group, page as u64, destination).unwrap();
        assert_eq!(destination, once);
        for edit in edits.iter().filter(|edit| edit.len != 0) {
            let len = edit.len as usize;
            println!(
                "{group} {:x} {} {}",
                edit.file_offset,
                hex(&edit.original[..len]),
                hex(&edit.replacement[..len])
            );
        }
    }
}
