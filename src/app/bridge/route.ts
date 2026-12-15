import { NextResponse } from 'next/server';

import { appUrl } from '../../lib/gateway';

export function GET() {
  return NextResponse.redirect(new URL('home', appUrl), 307);
}
