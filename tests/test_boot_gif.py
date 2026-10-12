from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BOARD=ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75'

def test_boot_plays_once_and_pairing_uses_last_frame():
    s=(BOARD/'esp32-s3-touch-amoled-1.75.cc').read_text()
    assert 'lv_gif_set_loop_count(ygsoul_boot_animation_, 1)' in s
    assert 'ShowYGSoulBootLogo(true)' in s
    assert 'ygsoul_boot_last.cbin' in s
    assert 'lv_gif_pause(ygsoul_boot_animation_)' in s
    assert 'ygsoul_boot_lvgl.h' not in s


def test_embedded_gif_and_pairing_image_preserve_user_last_frame():
    import io
    import re
    from PIL import Image
    header=(BOARD/'assets/source_arrays/ygsoul_boot_gif.h').read_text()
    raw=bytes(int(x,16) for x in re.findall(r'0x([0-9a-f]{2})',header))
    gif=Image.open(io.BytesIO(raw))
    assert gif.size==(360,360)
    assert gif.n_frames==10
    gif.seek(gif.n_frames-1)
    saved=Image.open(BOARD/'assets/ygsoul_boot_last.png').convert('RGB')
    assert saved.tobytes()==gif.convert('RGB').tobytes()


def test_actual_boot_display_switches_animation_and_still(tmp_path):
    import subprocess
    source=(BOARD/'esp32-s3-touch-amoled-1.75.cc').read_text()
    start=source.index('    void ShowYGSoulBootLogo(')
    method=source[start:source.index('\n    }',start)+6]
    host=r'''
#include <cassert>
struct Obj {bool hidden=false;bool paused=false;};
using lv_obj_t=Obj;
const int LV_OBJ_FLAG_HIDDEN=1;
void lv_obj_add_flag(Obj* o,int){o->hidden=true;}
void lv_obj_remove_flag(Obj* o,int){o->hidden=false;}
void lv_gif_pause(Obj* o){o->paused=true;}
void lv_gif_resume(Obj* o){o->paused=false;}
void lv_eaf_pause(Obj* o){o->paused=true;}
int lv_color_black(){return 0;}
Obj screen;
Obj* lv_screen_active(){return &screen;}
void lv_obj_set_style_bg_color(Obj*,int,int){}
struct Display {
Obj image,still,animation,emoji,label,status,container;
bool showing_boot_logo_=false;
Obj* ygsoul_boot_image_=&still;
Obj* ygsoul_boot_animation_=&animation;
Obj* ygsoul_image_=&image;
Obj* ygsoul_role_animation_=nullptr;
Obj* emoji_box_=&emoji;
Obj* emoji_label_=&label;
Obj* status_label_=&status;
Obj* container_=&container;
void RaiseYGSoulChrome(){}
void ApplyYGSoulOverlayStyle(){}
'''+method+r'''
};
int main(){Display d;d.ShowYGSoulBootLogo(true);
assert(d.still.hidden&&!d.animation.hidden&&!d.animation.paused);
d.ShowYGSoulBootLogo();assert(!d.still.hidden&&d.animation.hidden&&d.animation.paused);
}
'''
    program=tmp_path/'boot.cc';binary=tmp_path/'boot';program.write_text(host)
    subprocess.run(['c++','-std=c++17',str(program),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_boot_images_cover_round_screen_and_theme_keeps_black():
    source=(BOARD/'esp32-s3-touch-amoled-1.75.cc').read_text()
    for obj in ('ygsoul_boot_image_', 'ygsoul_boot_animation_'):
        assert f'lv_image_set_scale({obj}, boot_scale)' in source
    assert '(DISPLAY_WIDTH * 256U + 359U) / 360U' in source
    theme=source[source.index('    virtual void SetTheme('):]
    assert 'if (showing_boot_logo_)' in theme
    assert 'lv_obj_set_style_bg_color(container_, lv_color_black(), 0)' in theme


def test_panel_stays_dark_until_boot_frame_is_drawn():
    source=(BOARD/'esp32-s3-touch-amoled-1.75.cc').read_text()
    assert '{0x51, (uint8_t[]){0x00}, 1, 0}' in source
    init=source[source.index('    void InitializeDisplay()'):source.index('    void InitializeTouch()')]
    assert 'RestoreBrightness()' not in init
    setup=source[source.index('    virtual void SetupUI()'):source.index('    bool OpenMediaMenu(')]
    ready = setup[setup.index('ShowYGSoulBootLogo(true)'):]
    assert ready.index('lv_refr_now(display_)') < ready.index('RestoreBrightness()')
