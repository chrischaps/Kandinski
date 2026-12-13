// audio.rhai — the car's voice, the air, and the radio.
//
// Loops are audio_source entities at volume 0; this script only moves their
// volume and pitch. The car's loops autoplay. The two music loops are
// `autoplay = false` and scripts/drive.rhai starts them (play_audio, Flint
// #2069) as its modes change, because the pulse reads its clock from the
// loop it started ("the radio" there). Flint pauses any loop at volume 0 and
// resumes it where it stopped, so a faded radio waits, it doesn't run on.
// One-shots answer the events scripts/drive.rhai publishes in game_state.
//
// The other cars are heard too, but not from here: drive.rhai hangs a loop on
// each car on the road (play_sound_on, Doppler on) because it is what knows
// when a car is on the road and how fast it goes. They play on the `traffic`
// bus (flint.toml), and this script sets that bus's level.
//
// Engine: two loops recorded at exact fundamentals (tools/gen_audio.py:
// engine_low 55 Hz, engine_high 110 Hz). Both are played at the same target
// frequency f(rpm, gear), so the crossfade never sounds like two engines.

let game = -1;
let id_low = -1;
let id_high = -1;
let id_wind = -1;
let id_skid = -1;
let id_off = -1;
let id_drive = -1;
let id_title = -1;
let seen_event_time = -100.0;
let seen_shift = 0.0;
let v_drive = 0.0;
let v_title = 0.0;
let rpm_s = 0.2;
let last_tick = 100;
let boost_s = 0.0;
let traffic_vol = -1.0;
let TRAFFIC_LEVEL = 0.85;      // the traffic bus against the player's own engine
// the count (points rolling into the score)
let id_roll = -1;
let roll_heat = 0.0;         // 0-1: how hard a bonus is pouring in, smoothed
let roll_road = 0.0;         // the road's own rate, smoothed (about 1 flat out)
let coin_acc = 0.0;          // how much of the next coin is owed
let coin_next = 1.0;         // ...and how much it takes: it varies, so coins never tick like a clock
let coin_seed = 20261204;    // its own dice: random() is one sequence for every script
let coin_last = 0;           // the sample last played, never the same twice running
let coin_run = 0;            // coins in this pour so far: each lands a step further up the scale
let pour_was = false;
let COIN_UP = [0, 3, 5, 7, 10, 12];      // semitones over D: the minor pentatonic the music is in
let COIN_TOP = [7, 12, 10, 12];          // a long pour stays up here
let COIN_LOW = [-5, -2, 0];              // the road's own coins: A, C, D below

fn on_init() {
    game = get_entity("game");
    id_low = get_entity("snd_engine_low");
    id_high = get_entity("snd_engine_high");
    id_wind = get_entity("snd_wind");
    id_skid = get_entity("snd_skid");
    id_off = get_entity("snd_offroad");
    id_drive = get_entity("snd_music_drive");
    id_title = get_entity("snd_music_title");
    id_roll = get_entity("snd_roll");
}

fn on_update() {
    if game < 0 { return; }
    let gs = get_component(game, "game_state");
    if gs == () { return; }
    let dt = min(delta_time(), 0.05);
    let mode = gs.mode;
    let sp = clamp(gs.speed / 83.0, 0.0, 1.0);
    let title = mode == "title" || mode == "tour" || mode == "brief" || mode == "settings";     // the attract loop and the menus over it
    // the two volume settings (hud.rhai's Settings screen)
    let vm = gs.vol_music;
    let vs = gs.vol_sfx;

    // ── engine ──────────────────────────────────────────────────
    rpm_s += (gs.rpm - rpm_s) * min(1.0, dt * 9.0);
    // 50 Hz at idle to 190 Hz at the limiter, a little higher in each gear
    boost_s += ((if gs.boosting { 1.0 } else { 0.0 }) - boost_s) * min(1.0, dt * 6.0);
    // an upshift cuts the power for a beat: the note sags and thins
    let cut = clamp(gs.shift_cut, 0.0, 1.0);
    let hz = (50.0 + 140.0 * rpm_s * rpm_s + 4.0 * gs.gear.to_float()) * (1.0 - 0.07 * cut) * (1.0 + 0.05 * boost_s);
    let mix = clamp((rpm_s - 0.30) / 0.45, 0.0, 1.0);
    let load = (0.55 + 0.45 * gs.throttle) * (1.0 - 0.35 * cut) + 0.12 * boost_s;
    let master = (if title { 0.22 } else if mode == "over" || mode == "finish" || mode == "results" { 0.45 } else { 0.80 }) * vs;
    set_field(id_low, "audio_source", "pitch", clamp(hz / 55.0, 0.3, 3.9));
    set_field(id_high, "audio_source", "pitch", clamp(hz / 110.0, 0.3, 3.9));
    set_field(id_low, "audio_source", "volume", (1.0 - mix * 0.75) * load * master * 0.62);
    set_field(id_high, "audio_source", "volume", mix * load * master * 0.50);

    // ── air, tyres, shoulder ────────────────────────────────────
    // the wind doubles as the turbo: boost pitches it up into a rush
    set_field(id_wind, "audio_source", "volume", clamp(sp * sp * (if title { 0.25 } else { 0.55 }) + 0.40 * boost_s, 0.0, 1.0) * vs);
    set_field(id_wind, "audio_source", "pitch", 0.7 + 0.6 * sp + 0.75 * boost_s);
    // tyres: louder the harder they slide, and the note falls as the angle grows
    let spin = if gs.crash > 0.0 { 1.0 } else { 0.0 };
    let ang = clamp(abs(gs.slip) / 0.6, 0.0, 1.0);
    set_field(id_skid, "audio_source", "volume", clamp(max(gs.skid * (0.45 + 0.3 * ang), spin * 0.8), 0.0, 1.0) * (if title { 0.0 } else { vs }));
    set_field(id_skid, "audio_source", "pitch", 0.95 + 0.3 * sp - 0.25 * ang + 0.2 * gs.wheelspin);
    set_field(id_off, "audio_source", "volume", gs.offroad * (0.25 + 0.6 * sp) * vs);
    set_field(id_off, "audio_source", "pitch", 0.7 + 0.7 * sp);
    // the world goes dull for a moment after a crash
    set_audio_lowpass(if gs.crash > 0.0 { 900.0 + 3000.0 * (1.6 - gs.crash) } else { 20000.0 });

    // ── the count: points rolling into the score ────────────────
    // drive.rhai counts a bonus into the readout over about a second, and
    // this is what that sounds like. A drum turning under everything (the
    // loop's detents come faster the more is pouring), and coins: a slow,
    // quiet few for the road's own points at speed, a run of them climbing
    // the scale for a bonus, further the bigger it is. It is kept low on
    // purpose: felt before it is listened to, and missed when it stops.
    let pour = gs.roll_bonus;                                   // points a second
    let pouring = pour > 1.0;
    let heat_t = pour / (pour + 2500.0);                        // a 1000-point bonus opens at a half
    roll_heat += (heat_t - roll_heat) * min(1.0, dt * (if heat_t > roll_heat { 18.0 } else { 6.0 }));
    roll_road += (clamp(gs.roll_base, 0.0, 1.3) - roll_road) * min(1.0, dt * 5.0);
    let road2 = roll_road * roll_road;                          // little until the car is really moving
    if id_roll >= 0 {
        set_field(id_roll, "audio_source", "volume", clamp(0.15 * road2 + 0.75 * roll_heat, 0.0, 1.0) * vs);
        set_field(id_roll, "audio_source", "pitch", 0.80 + 0.20 * roll_road + 0.50 * roll_heat);
    }
    if pouring && !pour_was { coin_acc = coin_next; coin_run = 0; }     // the first coin lands with the bonus
    if !pouring { coin_run = 0; }
    pour_was = pouring;
    coin_acc += (1.3 * road2 + 13.0 * heat_t) * dt;                     // coins a second
    if coin_acc >= coin_next {
        coin_acc = 0.0;
        coin_seed = (coin_seed * 1103515245 + 12345) % 2147483648;
        let r1 = ((coin_seed / 65536) % 1024).to_float() / 1024.0;
        coin_seed = (coin_seed * 1103515245 + 12345) % 2147483648;
        let r2 = ((coin_seed / 65536) % 1024).to_float() / 1024.0;
        coin_next = 0.62 + 0.76 * r1;
        coin_last = (coin_last + 1 + (r2 * 2.0).to_int()) % 3;
        let semi = if !pouring { COIN_LOW[(r1 * 3.0).to_int()] }
            else if coin_run < COIN_UP.len() { COIN_UP[coin_run] }
            else { COIN_TOP[coin_run % COIN_TOP.len()] };
        let vol = if pouring { 0.14 + 0.20 * roll_heat } else { 0.10 };
        let name = if coin_last == 0 { "audio/coin_a.ogg" } else if coin_last == 1 { "audio/coin_b.ogg" } else { "audio/coin_c.ogg" };
        play_sound(name, vol * (0.85 + 0.3 * r2) * vs, 2.0 ** (semi.to_float() / 12.0));
        if pouring { coin_run += 1; }
    }

    // ── the radio ───────────────────────────────────────────────
    let want_drive = if mode == "drive" || mode == "countdown" { 0.80 } else if mode == "finish" || mode == "results" { 0.50 } else if mode == "over" { 0.18 } else { 0.0 };
    let want_title = if title { 0.75 } else { 0.0 };
    v_drive += (want_drive - v_drive) * min(1.0, dt * 1.6);
    v_title += (want_title - v_title) * min(1.0, dt * 1.6);
    set_field(id_drive, "audio_source", "volume", v_drive * vm);
    set_field(id_title, "audio_source", "volume", v_title * vm);

    // ── the other cars ──────────────────────────────────────────
    let tv = TRAFFIC_LEVEL * vs;
    if abs(tv - traffic_vol) > 0.001 { set_bus_volume("traffic", tv, 0.1); traffic_vol = tv; }

    // ── one-shots ───────────────────────────────────────────────
    if gs.event_time != seen_event_time {
        seen_event_time = gs.event_time;
        let e = gs.event;
        if e == "count" { play_sound("audio/count_beep.ogg", 0.8 * vs); }
        else if e == "go" { play_sound("audio/count_go.ogg", 0.9 * vs); }
        else if e == "start" || e == "ui_ok" { play_sound("audio/ui_select.ogg", 0.8 * vs); }
        else if e == "ui_move" { play_sound("audio/ui_select.ogg", 0.35 * vs, 1.6); }
        else if e == "ui_no" { play_sound("audio/ui_select.ogg", 0.5 * vs, 0.55); }
        else if e == "stage" { play_sound("audio/stage.ogg", 0.6 * vs); }
        else if e == "checkpoint" { play_sound("audio/checkpoint.ogg", 0.9 * vs); play_sound("audio/stage.ogg", 0.7 * vs); }
        else if e == "finish" { play_sound("audio/finish.ogg", 1.0 * vs); }
        else if e == "over" { play_sound("audio/game_over.ogg", 0.9 * vs); }
        else if (e == "crash" || e == "bump") && gs.event_placed {
            // with another car: heard where it was, from its side (a placed
            // sound straight ahead is 2.7 dB under a bus one, hence the 1.35)
            let hit = if e == "crash" { "audio/crash.ogg" } else { "audio/bump.ogg" };
            play_sound_at(hit, gs.event_x, gs.event_y, gs.event_z,
                #{ volume: min((if e == "crash" { 1.0 } else { 0.9 }) * 1.35 * vs, 2.0), pitch: if e == "crash" { 1.0 } else { 0.9 + random() * 0.2 },
                   min_distance: 14.0, max_distance: 80.0 });
        }
        else if e == "crash" { play_sound("audio/crash.ogg", 1.0 * vs); }
        else if e == "bump" { play_sound("audio/bump.ogg", 0.9 * vs, 0.9 + random() * 0.2); }
        // the pass itself is heard now (the car's own voice going by): the
        // whoosh is the close one's reward, under its chime
        else if e == "near_miss" { play_sound("audio/near_miss.ogg", 0.7 * vs); play_sound("audio/whoosh.ogg", 0.45 * vs, 0.9 + random() * 0.3); }
        else if e == "boost" { play_sound("audio/whoosh.ogg", 0.9 * vs, 0.6); play_sound("audio/shift.ogg", 0.5 * vs, 1.5); }
        else if e == "drift" { play_sound("audio/near_miss.ogg", 0.55 * vs, 1.25); }
        else if e == "air" { play_sound("audio/bump.ogg", 0.6 * vs, 0.7); }
        else if e == "spin" { play_sound("audio/whoosh.ogg", 0.7 * vs, 0.7); }
    }
    if gs.shifted != seen_shift {
        seen_shift = gs.shifted;
        if !title { play_sound("audio/shift.ogg", 0.5 * vs); }
    }
    // the last ten seconds tick
    let secs = (gs.time_left + 0.999).to_int();
    if mode == "drive" && secs < last_tick && secs <= 10 && secs > 0 { play_sound("audio/tick.ogg", 0.8 * vs); }
    last_tick = secs;
}
