#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <sys/socket.h>

/* Raw Ethernet packet injection through /dev/bpf* for the macOS utun engine.
 * Adapted from Flowseal/zapret-mac-discord-youtube (MIT). */
bool macsend_preinit(void);
void macsend_cleanup(void);
bool macsend_packet(sa_family_t family, const void *packet, size_t length);
