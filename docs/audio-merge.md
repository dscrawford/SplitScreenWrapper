# The audio merge: the math

`splitscreen/merge.py` takes one 10 ms block from each player's stream and returns
one block, 10 ms late. A sound that several players hear comes out once; a sound
only one player hears comes out at its own level. Two questions are answered for
every block:

1. **Are streams *i* and *j* playing the same sound?** One number per pair, $s_{ij}$.
2. **How much of stream *i* is already played by an earlier stream *j*?** One number
   per pair *per frequency*, which gives stream *i*'s gain at that frequency.

The output is each stream's spectrum times its gains, summed and turned back into
samples.

## Notation

| | |
|---|---|
| $R = 48000$ | sample rate |
| $B = 480$ | block, 10 ms |
| $N = 2B = 960$ | analysis frame, 20 ms (`FRAME`) |
| $x_i$ | stream $i$'s samples, $i = 0 \dots P-1$, stereo |
| $X_i[k]$ | stream $i$'s spectrum at bin $k$, $k = 0 \dots 480$, 50 Hz apart |

Streams are ordered: stream 0 is never turned down, and stream $i$ is compared
only with streams $j < i$. That order decides *which* copy is kept, not how loud
the result is.

## 1. Same sound or not: $s_{ij}$

Each block is reduced to mono and decimated by 4 to 12 kHz (the mean of the two
channels, then the mean of every 4 samples). Each stream keeps the last
$W + L = 512 + 240$ decimated samples, about 63 ms: $h_i$. Its newest $W$ samples,
about 43 ms, are $r_i$.

Copies of a sound in two streams are not sample-aligned (each player's audio has
its own buffer in front of it), so $r_i$ is compared with every window of $h_j$ up
to $L = 240$ samples (20 ms) earlier. The best normalised correlation is

$$
\rho(r_i, h_j) = \max_{0 \le \ell \le L}
\frac{\sum_n r_i[n]\, h_j[n+\ell]}
     {\sqrt{\sum_n r_i[n]^2 \;\sum_n h_j[n+\ell]^2}}
$$

and, since either stream can be the one that's behind,
$\rho_{ij} = \max\big(\rho(r_i, h_j),\ \rho(r_j, h_i)\big)$.

A delayed copy gives $\rho \approx 1$. Unrelated audio peaks near 0.15 over 241
lags. This is mapped to a weight between 0 and 1:

$$
s_{ij} = \operatorname{clip}\!\left(\frac{\rho_{ij} - 0.3}{0.9 - 0.3},\ 0,\ 1\right)
$$

(`KNEE = 0.3`, `FULL = 0.9`). If either stream is silent over the frame being mixed
(mean square of its last 20 ms below $10^{-7}$, about −70 dBFS), $s_{ij} = 0$.

## 2. Into frequencies

The frame mixed is the previous block followed by this one, $N = 960$ samples,
tapered by a square-root Hann window and transformed:

$$
w[n] = \sqrt{\tfrac12 - \tfrac12\cos\tfrac{2\pi n}{N}}, \qquad
X_{i,c}[k] = \sum_{n=0}^{N-1} w[n]\, x_{i,c}[n]\, e^{-2\pi \mathrm{j} kn/N}
$$

per channel $c$. A stream's magnitude at bin $k$ is the mean over the two channels,
$M_i[k] = \tfrac12 \sum_c |X_{i,c}[k]|$.

What stream $j$ *covers* at bin $k$ is the louder of this frame and the last,
$C_j[k] = \max(M_j[k],\ M_j^{\text{prev}}[k])$, so that a copy that arrives a few
milliseconds earlier in $j$ than in $i$ still counts.

## 3. The gain at each frequency

Stream $i$ is turned down at bin $k$ by the share of it that an earlier, similar
stream already plays there:

$$
c_{ij}[k] = \min\!\left(1,\ \frac{C_j[k]}{M_i[k]}\right), \qquad
g^\ast_i[k] = \min\!\Big(1,\ \min_{j<i}\big(1 - s_{ij}\, c_{ij}[k]\big)\Big)
$$

and $g^\ast_0[k] = 1$. Read the formula like this:

- **A copy** ($s = 1$, same magnitude): $c = 1$, so $g^\ast = 0$. Stream $j$ already plays it.
- **A quieter copy**, $x_i = a\,x_j$ with $a < 1$: $c = 1$, so $g^\ast = 0$.
- **A louder copy**, $x_i = a\,x_j$ with $a > 1$: $c = 1/a$, $g^\ast = 1 - 1/a$, and
  $g^\ast a + 1 = a$: the sum is as loud as the louder copy, not $1 + a$.
- **A bin only stream *i* has** (its own sound, at a frequency the shared sound
  doesn't use): $C_j[k] \approx 0$, so $g^\ast = 1$. It keeps its level.
- **A different sound** ($s = 0$): $g^\ast = 1$ everywhere. Different sounds add up
  as they would without the merge.

The gain is per frequency, not per stream, because of what a player hears: music
that every player hears, plus sounds of their own. A single gain for the whole
stream had to turn down that player's own sounds along with their copy of the
music. In a test scene those sounds kept only 52–72% of their level, and this is
what was heard as "muffled". Per frequency the music's bins go and the player's
own bins stay.

## 4. Gains over time

A gain falls at once and rises halfway back each block, or at once when nothing
is left to copy:

$$
g_i[k] \leftarrow
\begin{cases}
g^\ast_i[k] & \text{if } g^\ast_i[k] < g_i[k] \text{ or } g^\ast_i[k] = 1 \\
g_i[k] + \tfrac12\big(g^\ast_i[k] - g_i[k]\big) & \text{otherwise}
\end{cases}
$$

(`RELEASE = 0.5`). Falling at once means a shared sound that starts in four
streams is too loud for at most one block. Rising slowly keeps gains from
flickering from frame to frame, which would sound like a warble.

## 5. Back to samples

$$
Y_c[k] = \sum_i g_i[k]\, X_{i,c}[k], \qquad
y_c[n] = w[n] \cdot \mathrm{IDFT}(Y_c)[n]
$$

Frames overlap by half. The first half of $y$ is added to the second half kept
from the last frame, and that sum is the block that goes out. The second half of
$y$ is kept for next time. Because $w^2$ is a periodic Hann window,
$w[n]^2 + w[n+B]^2 = 1$, so when every gain is 1 the output is exactly the input
summed, one block late (`LATENCY = B`). Changing a gain between frames
cross-fades over 10 ms, so it never clicks. Samples are clipped to 16 bits, not
wrapped.

## Worked example

Four players hear the same chest-open jingle $S$, 0, 3, 7 and 12 ms apart. Player 2
also hears their own sword swing $P$, a noise burst.

- $\rho \approx 1$ for every pair, so $s_{ij} = 1$.
- Bins where only $S$ sounds: stream 0 keeps 1, and streams 1–3 have
  $C_0 \approx M_i$, so they get 0. The jingle plays once.
- Bins where only $P$ sounds: in stream 1, $C_0 \approx 0$, so the gain is 1. The swing plays at full level.
- Bins with both: stream 1's gain is $1 - |S|/|S+P|$, which keeps roughly the part
  of $P$ that sticks out above $S$.

Measured on a scene like that (`tests/test_merge.py` and the GOTG #167 chart):
the merged loudness follows one copy within 1.5 dB in 99% of 10 ms blocks, the
player's own sound effects keep 85–92% of their level (52–72% with a single gain
for the whole stream), and two different tunes keep 100%.

## Limits

- **Overlap with a louder shared sound.** Where a player's own sound shares a bin
  with a louder shared sound, the gain is set by the shared sound and part of the
  player's own sound in that bin goes too. Noise 12 dB below a square-wave melody
  keeps about 54% (`test_a_sound_one_player_hears_over_a_shared_one_keeps_its_level`).
- **Resolution.** Bins are 50 Hz wide and frames 20 ms long. Two sounds closer
  than that in frequency are treated as one, and the onset of a copy that arrives
  up to a frame late can be heard twice for one block.
- **Matching window.** Copies more than 20 ms apart are not matched and play summed.
- **One $s$ for the whole spectrum.** Two different sounds that happen to correlate
  above 0.3 (the same note on the same instrument) are partly treated as copies.
- **Latency.** 10 ms recording (`parec`) + 10 ms frame + 20 ms playback (`pacat`),
  about 40 ms in all.
- **Cost.** About 3 ms of CPU per 10 ms block with four streams. Most of it goes
  to the correlations, $O(P^2 \cdot W \cdot L)$; the FFTs are cheap.
