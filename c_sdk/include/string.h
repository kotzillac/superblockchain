/* SPDX-License-Identifier: GPL-3.0-or-later */

#ifndef STRING_H
#define STRING_H

// size_t is defined in dochacoin.h for freestanding environment
#include "dochacoin.h"

void *memcpy(void *dst, const void *src, size_t n);
void *memset(void *s, int c, size_t n);
int memcmp(const void *s1, const void *s2, size_t n);
size_t strlen(const char *s);
int strcmp(const char *s1, const char *s2);

#endif