package capture

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unsafe"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

// The kernel's control interface (<sound/asound.h>), spoken directly so that
// setting a level needs no mixer program on the appliance. The layouts are the
// 64-bit ones. On a 32-bit kernel interface the request numbers differ, so it
// answers with an error rather than misreading a structure.

const (
	ifaceMixer = 2

	kindBool    = 1
	kindInteger = 2
	kindEnum    = 3

	accessRead    = 1 << 0
	accessWrite   = 1 << 1
	accessTLVRead = 1 << 4

	ioctlElemList  = 0xc0505510
	ioctlElemInfo  = 0xc1105511
	ioctlElemRead  = 0xc4c85512
	ioctlElemWrite = 0xc4c85513
	ioctlTLVRead   = 0xc008551a

	// maxElements bounds what a card may claim to have.
	maxElements = 4096
)

type elemID struct {
	numid     uint32
	iface     int32
	device    uint32
	subdevice uint32
	name      [44]byte
	index     uint32
}

type elemList struct {
	offset, space, used, count uint32
	pids                       *elemID
	_                          [56]byte
}

type elemInfo struct {
	id     elemID
	kind   int32
	access uint32
	count  uint32
	owner  int32
	value  [128]byte
	_      [64]byte
}

type elemValue struct {
	id       elemID
	indirect uint32
	_        uint32
	value    [1024]byte
	_        [128]byte
}

type alsaControls struct{ fd int }

func openControls(node string) (*alsaControls, error) {
	fd, err := syscall.Open(node, syscall.O_RDWR|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	switch {
	case errors.Is(err, syscall.EACCES), errors.Is(err, syscall.EPERM):
		return nil, errors.New("this process may not change the sound card's settings: its account must be in the \"audio\" group")
	case err != nil:
		return nil, errors.New("the sound card's settings cannot be opened")
	}
	return &alsaControls{fd: fd}, nil
}

func (c *alsaControls) Close() error { return syscall.Close(c.fd) }

func (c *alsaControls) ioctl(req uintptr, arg unsafe.Pointer) error {
	for {
		_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(c.fd), req, uintptr(arg))
		switch errno {
		case 0:
			return nil
		case syscall.EINTR:
			continue
		}
		return fmt.Errorf("the sound card refused a settings request: %w", errno)
	}
}

func (c *alsaControls) elements() ([]element, error) {
	var l elemList
	if err := c.ioctl(ioctlElemList, unsafe.Pointer(&l)); err != nil {
		return nil, err
	}
	if l.count == 0 || l.count > maxElements {
		return nil, nil
	}
	ids := make([]elemID, l.count)
	l = elemList{space: uint32(len(ids)), pids: &ids[0]}
	if err := c.ioctl(ioctlElemList, unsafe.Pointer(&l)); err != nil {
		return nil, err
	}
	var out []element
	for _, id := range ids[:min(int(l.used), len(ids))] {
		info := elemInfo{id: id}
		if err := c.ioctl(ioctlElemInfo, unsafe.Pointer(&info)); err != nil {
			continue // it went away between the two requests
		}
		if info.access&accessRead == 0 {
			continue
		}
		name, _, _ := bytes.Cut(info.id.name[:], []byte{0})
		e := element{
			numid: info.id.numid, iface: info.id.iface, name: string(name), index: info.id.index,
			kind: info.kind, writable: info.access&accessWrite != 0, count: int(info.count),
		}
		switch e.kind {
		case kindInteger:
			if e.count > 128 {
				continue
			}
			e.min = int64(binary.NativeEndian.Uint64(info.value[0:]))
			e.max = int64(binary.NativeEndian.Uint64(info.value[8:]))
			if info.access&accessTLVRead != 0 {
				e.lo, e.step, e.hasDB = parseDBScale(c.tlv(e.numid), e.min, e.max)
			}
		case kindEnum:
			if e.items = c.enumItems(info); e.items == nil {
				continue
			}
		case kindBool:
			if e.count > 128 {
				continue
			}
		default:
			continue
		}
		out = append(out, e)
	}
	return out, nil
}

func (c *alsaControls) enumItems(info elemInfo) []string {
	n := binary.NativeEndian.Uint32(info.value[0:])
	if n == 0 || n > 64 {
		return nil
	}
	var out []string
	for i := uint32(0); i < n; i++ {
		q := elemInfo{id: info.id}
		binary.NativeEndian.PutUint32(q.value[4:], i)
		if err := c.ioctl(ioctlElemInfo, unsafe.Pointer(&q)); err != nil {
			return nil
		}
		name, _, _ := bytes.Cut(q.value[8:72], []byte{0})
		out = append(out, string(name))
	}
	return out
}

// tlv reads a control's description words: struct snd_ctl_tlv and its payload.
func (c *alsaControls) tlv(numid uint32) []uint32 {
	const words = 64
	buf := [2 + words]uint32{numid, words * 4}
	if err := c.ioctl(ioctlTLVRead, unsafe.Pointer(&buf[0])); err != nil {
		return nil
	}
	return buf[2:]
}

// parseDBScale reads a control's dB scale (<sound/tlv.h>). Scales that are not
// a straight line are reported as absent.
func parseDBScale(w []uint32, lo, hi int64) (first, step float64, ok bool) {
	if len(w) < 4 || hi <= lo {
		return 0, 0, false
	}
	a := float64(int32(w[2])) / 100
	switch w[0] {
	case 1: // lowest level, then one step
		step = float64(w[3]&0xffff) / 100
	case 4, 5: // lowest and highest level
		step = (float64(int32(w[3]))/100 - a) / float64(hi-lo)
	}
	return a, step, step > 0
}

func (c *alsaControls) read(e element) ([]int64, error) {
	v := elemValue{id: elemID{numid: e.numid}}
	if err := c.ioctl(ioctlElemRead, unsafe.Pointer(&v)); err != nil {
		return nil, err
	}
	out := make([]int64, e.count)
	for i := range out {
		if e.kind == kindEnum {
			out[i] = int64(binary.NativeEndian.Uint32(v.value[4*i:]))
		} else {
			out[i] = int64(binary.NativeEndian.Uint64(v.value[8*i:]))
		}
	}
	return out, nil
}

func (c *alsaControls) write(e element, values []int64) error {
	v := elemValue{id: elemID{numid: e.numid}}
	for i, x := range values {
		if e.kind == kindEnum {
			binary.NativeEndian.PutUint32(v.value[4*i:], uint32(x))
		} else {
			binary.NativeEndian.PutUint64(v.value[8*i:], uint64(x))
		}
	}
	return c.ioctl(ioctlElemWrite, unsafe.Pointer(&v))
}

// --- which card, and which of its inputs ----------------------------------

// cardInput finds the card behind an address and the input's place among that
// card's capture devices.
func (c *SystemCatalog) cardInput(a Address) (card, pos int, err error) {
	if a.Scheme == SchemePulse {
		return 0, 0, errors.New("the level of this input is set by the sound server it comes from, not here")
	}
	devs, err := c.ALSA.Devices()
	if err != nil {
		return 0, 0, errors.New("this host's sound devices cannot be listed")
	}
	id, dev, named := "", 0, false
	if a.Scheme == SchemeALSA {
		if id, dev, named = hardwareName(a.Name); !named {
			return 0, 0, errors.New("the level of this input cannot be set here, because its name does not say which sound card it is; " +
				"pick the sound card from the list instead")
		}
	}
	card = -1
	for _, d := range devs {
		match := d.ID == a.Base
		if named {
			match = d.DeviceIndex == dev && (id == strconv.Itoa(d.CardIndex) ||
				id == strings.TrimSpace(readFileString(filepath.Join(c.ALSA.procRoot(), fmt.Sprintf("card%d", d.CardIndex), "id"))))
		}
		if match {
			card, dev = d.CardIndex, d.DeviceIndex
			break
		}
	}
	if card < 0 {
		return 0, 0, errors.New("the input device is not connected")
	}
	for _, d := range devs {
		if d.CardIndex == card && d.DeviceIndex < dev {
			pos++
		}
	}
	return card, pos, nil
}

// hardwareName reads the card and device out of an ALSA name that states them:
// "hw:1,0", "plughw:CARD=USB,DEV=0".
func hardwareName(name string) (card string, dev int, ok bool) {
	plugin, args, found := strings.Cut(name, ":")
	if !found {
		return "", 0, false
	}
	switch plugin {
	case "hw", "plughw", "dsnoop", "sysdefault", "front":
	default:
		return "", 0, false
	}
	for i, arg := range strings.Split(args, ",") {
		k, v, keyed := strings.Cut(arg, "=")
		switch {
		case keyed && k == "CARD", !keyed && i == 0:
			if card = v; !keyed {
				card = arg
			}
		case keyed && k == "DEV", !keyed && i == 1:
			if !keyed {
				v = arg
			}
			n, err := strconv.Atoi(v)
			if err != nil {
				return "", 0, false
			}
			dev = n
		}
	}
	return card, dev, card != ""
}

func (c *SystemCatalog) withChain(a Address, connector string, do func(*inputChain) error) error {
	card, pos, err := c.cardInput(a)
	if err != nil {
		return err
	}
	ctl, err := openControls(fmt.Sprintf("%s/controlC%d", c.ALSA.devRoot(), card))
	if err != nil {
		return err
	}
	defer ctl.Close()
	chain, err := chainFor(ctl, pos, connector)
	if err != nil {
		return err
	}
	return do(chain)
}

// ReadControls implements Mixer.
func (c *SystemCatalog) ReadControls(a Address) (out Controls, err error) {
	err = c.withChain(a, "", func(ch *inputChain) (e error) { out, e = ch.controls(); return })
	return out, err
}

// ApplyControls implements Mixer.
func (c *SystemCatalog) ApplyControls(a Address, set model.InputSetting) (changed bool, err error) {
	err = c.withChain(a, set.Connector, func(ch *inputChain) (e error) { changed, e = ch.apply(set); return })
	return changed, err
}
