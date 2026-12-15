import { NextResponse } from 'next/server';

import { appUrl } from '../../lib/gateway';

export function GET() {
  return NextResponse.redirect(new URL('portfolio', appUrl), 307);
}
